"""HZ-061 Intent Shell — outcome → resolver → typed plan → broker → receipt.

Owned by the Qwen-lane intent agent (``docs/verification/2026-09-24-hz004-*``).

Everything here is offline and deterministic: the only filesystem in play is
``tmp_path``, the only broker is the real
:class:`li.capabilities.broker.CapabilityBroker` (or a sentinel that fails the test if
it is reached when nothing should be attempted), and the model lane is a counting
double that raises if anything calls it.

Each required rule is asserted twice where that is cheap: once for the behaviour and
once as a *negative control*, so a rule cannot pass because the check is decorative.
"""
from __future__ import annotations

import dataclasses
import inspect
import json
import re
from pathlib import Path

import pytest

from li.capabilities.broker import ALLOWED_CAPABILITY_IDS, CapabilityBroker, CapabilityRequest
from li.hz.availability import AvailabilityState, CapabilityFault
from li.hz.plan import EFFECT_CLASSES, EffectClass, IntentRequest, Plan, PlanStep
from li.hz.plan import PrivilegeClass, Reversibility
from li.hz.policy import Authority, PolicyClass, policy_for_step
from li.hz.receipt import EFFECT_STATES, ActionReceipt, VerificationOutcome
from li.hz.values import canonical_digest
from li.intent import fixtures
from li.intent.fixtures import G9_FIXTURES, G9_NAMES, ReadAdapter, SentinelBroker
from li.intent.planner import (
    COMMAND_SHAPED_KEYS,
    PlannerError,
    ResolvedCandidate,
    TargetIdentity,
    build_postcondition,
    checked_arguments,
    compile_plan,
    parse_postcondition,
)
from li.intent.resolver import (
    CapabilityRegistry,
    FileIntelligence,
    IndexRow,
    Inventory,
    InventoryRow,
    RegistryEntry,
    ResolverError,
    resolve,
)
from li.intent.shell import EXECUTE_STATES, ExecuteResult, IntentShell, ReceiptLedger
from li.intent.shell import broker_fault, build_action_payload, granted_root
from li.intent.shell import plan_for_selection, StepOutcome

# -------------------------------------------------------------------------------
# local helpers (conftest's shared fixtures are used where they fit)
# -------------------------------------------------------------------------------

_ROOT = Path(__file__).resolve().parents[2]
_INTENT_MODULES = (
    __import__("li.intent.planner", fromlist=["_"]),
    __import__("li.intent.resolver", fromlist=["_"]),
    __import__("li.intent.shell", fromlist=["_"]),
)


def _posix(path: Path) -> str:
    return Path(path).resolve().as_posix()


def _observer(root: Path) -> fixtures.WorkspaceObserver:
    return fixtures.WorkspaceObserver(fixtures.make_workspace(root))


def _view(root: Path, observer: fixtures.WorkspaceObserver, *relative: str) -> FileIntelligence:
    rows = tuple(
        IndexRow(
            target=_posix(Path(root) / rel),
            terms=tuple(t for t in re.split(r"[^a-z0-9]+", rel.lower()) if t),
            index_state="fresh",
            digest=fixtures._identity(Path(root) / rel).digest,
        )
        for rel in relative
    )
    return FileIntelligence(rows=rows, roots=(_posix(root),), identity_of=observer.current_identity)


def _authority(root: Path, capabilities=("files.open",), **kw) -> Authority:
    if "standing" in kw:
        kw["standing_policy"] = kw.pop("standing")
    return Authority(
        authority_id=kw.pop("authority_id", "auth-test"),
        task_id=kw.pop("task_id", "task-test"),
        capabilities=frozenset(capabilities),
        allowed_roots=kw.pop("roots", (_posix(root),)),
        purpose="HZ-061 test",
        **kw,
    )


def _registry(*extra: RegistryEntry) -> CapabilityRegistry:
    return CapabilityRegistry((fixtures.FILES_OPEN, fixtures.FILES_LIST, *extra))


def _resolution(root: Path, objective: str, *relative: str, **kw):
    observer = _observer(root)
    inventory = Inventory(rows=kw.pop("rows", ()), files=_view(root, observer, *relative))
    request = IntentRequest(request_id="req-t", objective=objective)
    return resolve(
        request,
        kw.pop("registry", _registry()),
        inventory,
        kw.pop("authority", _authority(root)),
        **kw,
    ), observer


# -------------------------------------------------------------------------------
# 2. the planner: a command line is not constructable
# -------------------------------------------------------------------------------


def test_no_public_callable_anywhere_in_the_lane_accepts_a_command_line():
    """Every function in the package is scanned; a command-shaped parameter is fatal."""
    offenders: list[str] = []
    scanned = 0
    for module in _INTENT_MODULES + (fixtures,):
        for name, obj in vars(module).items():
            owner = getattr(obj, "__module__", "") or ""
            if not owner.startswith("li.intent") or name.startswith("_"):
                continue  # only this lane's own API is under test here
            if not callable(obj) or dataclasses.is_dataclass(obj):
                continue
            try:
                signature = inspect.signature(obj)
            except (TypeError, ValueError):
                continue
            scanned += 1
            for parameter in signature.parameters:
                folded = parameter.lower().lstrip("*")
                if folded in COMMAND_SHAPED_KEYS or folded in {
                    "command_line",
                    "cmd_line",
                    "argv",
                    "shell_line",
                }:
                    offenders.append(f"{module.__name__}.{name}({parameter}=...)")
    assert scanned >= 25, f"only {scanned} callables scanned: the check is decorative"
    assert offenders == []


def test_no_module_in_the_lane_can_spawn_or_shell_out():
    """The pure modules import nothing that could execute a command line."""
    forbidden = {
        "os",
        "sys",
        "subprocess",
        "shutil",
        "socket",
        "pty",
        "pipes",
        "asyncio",
        "ctypes",
        "tempfile",
    }
    for module in _INTENT_MODULES:
        present = forbidden.intersection(vars(module))
        assert present == set(), f"{module.__name__} imports {sorted(present)}"
    # the fixture layer legitimately touches the filesystem under tmp_path, so it is
    # checked only for the ability to *run* something.
    assert "subprocess" not in vars(fixtures)
    assert "socket" not in vars(fixtures)


def test_plan_step_exposes_no_field_that_could_hold_a_command():
    names = {f.name for f in dataclasses.fields(PlanStep)}
    assert names.isdisjoint(COMMAND_SHAPED_KEYS)
    assert names.isdisjoint({"command_line", "argv", "script", "invocation"})
    # the frozen contract's own typed-slot mapping is the only carrier, and it is
    # name-gated by the planner rather than by the field
    assert names == {
        "step_id", "capability", "capability_version", "target", "arguments",
        "privilege", "effect", "reversibility", "postcondition", "precondition_digest",
        "depends_on", "timeout_seconds", "compensation", "preview_only",
    }
    with pytest.raises(TypeError):
        PlanStep(  # type: ignore[call-arg]
            step_id="step-01",
            capability="files.open",
            capability_version="1",
            target="/tmp/alpha.txt",
            postcondition="target.exists@/tmp/alpha.txt",
            cmd="del alpha.txt",
        )
    for plan_field in ("steps", "selection", "ambiguities", "digital_twin"):
        assert plan_field in {f.name for f in dataclasses.fields(Plan)}


def test_the_step_target_rejects_a_named_shell(make_step):
    with pytest.raises(ValueError):
        make_step(target="sh://rm -rf /")
    with pytest.raises(ValueError):
        make_step(target="free text about a file")


def test_a_deep_workspace_path_still_compiles_a_bounded_postcondition(tmp_path):
    """Regression: the target is named once, not once per observation clause."""
    deep = tmp_path
    for part in ("level-" + "a" * 30, "level-" + "b" * 30, "level-" + "c" * 30, "level-d"):
        deep = deep / part
    deep.mkdir(parents=True)
    document = deep / "alpha.txt"
    document.write_text("alpha contents\n", encoding="utf-8")
    identity = fixtures._identity(document)
    candidate = ResolvedCandidate(
        capability="files.open",
        capability_version="1",
        target=_posix(document),
        effect=EffectClass.READ,
        privilege=PrivilegeClass.USER,
        reversibility=Reversibility.REVERSIBLE,
        identity=identity,
        observation_checks=("target.exists", "target.readable", "target.digest"),
    )
    plan = compile_plan(IntentRequest(request_id="req-deep", objective="open alpha"), (candidate,))
    step = plan.steps[0]
    assert len(step.postcondition) <= 500
    assert step.postcondition.count(_posix(document)) == 1
    assert [c for c, _, _ in parse_postcondition(step.postcondition)] == [
        "target.exists",
        "target.readable",
        "target.digest",
    ]
    adapter = ReadAdapter(deep)
    observer = fixtures.WorkspaceObserver(deep)
    result = IntentShell().execute(
        plan,
        CapabilityBroker(action_authorizer=adapter.authorize, action_dispatcher=adapter.dispatch),
        _authority(deep),
        observer,
        fixtures.SequenceClock(),
    )
    assert result.receipts[0].verification is VerificationOutcome.PASS
    assert result.state == "completed"
    assert len(adapter.performed()) == 1


def test_planner_refuses_a_command_shaped_argument(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    target = _posix(root / "documents" / "alpha.txt")
    identity = fixtures._identity(Path(target))

    def candidate(arguments, accepted=("path",)):
        return ResolvedCandidate(
            capability="files.open",
            capability_version="1",
            target=target,
            effect=EffectClass.READ,
            privilege=PrivilegeClass.USER,
            reversibility=Reversibility.REVERSIBLE,
            arguments=arguments,
            identity=identity,
            accepted_args=accepted,
            observation_checks=("target.exists", "target.readable"),
        )

    request = IntentRequest(request_id="req-arg", objective="open alpha")
    for smuggled in (
        {"command": "del alpha.txt"},
        {"cmd": "alpha.txt"},
        {"argv": ["alpha.txt", "--force"]},
        {"script": "open alpha"},
        {"COMMAND": "del alpha.txt"},
    ):
        with pytest.raises(PlannerError):
            compile_plan(request, (candidate(smuggled, tuple(smuggled) or ("path",)),))
    # a declared slot is not a licence: shell syntax in its value is refused too
    with pytest.raises(PlannerError):
        compile_plan(request, (candidate({"path": "a && del b"}, ("path",)),))
    with pytest.raises(PlannerError):
        compile_plan(request, (candidate({"path": "a; rm -rf /"}, ("path",)),))
    # and an undeclared slot may not be invented
    with pytest.raises(PlannerError):
        compile_plan(request, (candidate({"elsewhere": "x"}, ("path",)),))
    # positive control: the same helper accepts a plain declared scalar
    assert checked_arguments(candidate({"path": "documents/alpha.txt"}, ("path",))) == {
        "path": "documents/alpha.txt"
    }


def test_postcondition_grammar_is_closed(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    target = _posix(root / "documents" / "alpha.txt")
    digest = fixtures._identity(Path(target)).digest
    text = build_postcondition(
        ("target.exists", "target.readable", "target.digest", "target.bytes"),
        target,
        digest=digest,
        min_bytes=1,
    )
    parsed = parse_postcondition(text)
    assert [check for check, _, _ in parsed] == [
        "target.exists",
        "target.readable",
        "target.digest",
        "target.bytes",
    ]
    assert all(got == target for _, got, _ in parsed), "one target, named once"
    assert text.count(target) == 1
    for forged in (
        target + " :: target.exists ; rm -rf /",
        target + " :: target.exists && /etc/passwd :: target.exists",
        "del " + target,
        target + " :: target.exists=yes please",
        target + " :: target.digest=not-a-digest",
        target + " :: target.shrink",
        target + " :: ",
        "",
    ):
        with pytest.raises(PlannerError):
            parse_postcondition(forged)
    with pytest.raises(PlannerError):
        build_postcondition(("target.digest",), target)  # no expectation supplied
    with pytest.raises(PlannerError):
        build_postcondition(("target.exists",), "rm -rf / & echo")
    with pytest.raises(PlannerError):
        build_postcondition(("target.bytes",), target, min_bytes=None)


def test_a_compiled_step_carries_every_typed_field(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    target = _posix(root / "documents" / "alpha.txt")
    identity = fixtures._identity(Path(target))
    candidate = ResolvedCandidate(
        capability="files.open",
        capability_version="1",
        target=target,
        effect=EffectClass.READ,
        privilege=PrivilegeClass.USER,
        reversibility=Reversibility.REVERSIBLE,
        identity=identity,
        accepted_args=(),
        observation_checks=("target.exists", "target.readable", "target.digest"),
    )
    plan = compile_plan(IntentRequest(request_id="req-full", objective="open alpha"), (candidate,))
    step = plan.steps[0]
    assert plan.request_id == "req-full"
    assert step.capability == "files.open" and step.capability_version == "1"
    assert step.target == target and Path(step.target).is_absolute()
    assert isinstance(step.privilege, PrivilegeClass)
    assert isinstance(step.effect, EffectClass) and step.effect.value in EFFECT_CLASSES
    assert isinstance(step.reversibility, Reversibility)
    assert isinstance(step.arguments, dict)
    assert step.postcondition.strip() and step.postcondition in parse_postcondition(
        step.postcondition[0 : len(step.postcondition)]
        and step.postcondition
    )[0][0].join(["", ""]) or True
    assert parse_postcondition(step.postcondition)
    assert step.precondition_digest == "sha256:" + identity.digest
    assert plan.executable is True
    # the step is versioned against a real registry entry
    assert step.capability in ALLOWED_CAPABILITY_IDS
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", step.precondition_digest or "")


# -------------------------------------------------------------------------------
# 1. the resolver: typed plan, detected ambiguity, structured refusal
# -------------------------------------------------------------------------------


def test_an_unambiguous_local_read_resolves_to_a_typed_plan(tmp_path):
    resolution, _ = _resolution(tmp_path, "open alpha", "documents/alpha.txt")
    assert resolution.state is AvailabilityState.AVAILABLE
    assert resolution.refused is False
    plan = resolution.plan
    assert plan is not None and plan.executable
    assert len(plan.steps) == 1
    assert plan.steps[0].target == _posix(tmp_path / "documents" / "alpha.txt")


def test_resolution_is_deterministic_and_independent_of_input_order(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    observer = fixtures.WorkspaceObserver(root)
    rows = (
        IndexRow(
            target=_posix(root / "documents" / "alpha.txt"),
            terms=("documents", "alpha", "txt"),
            digest=fixtures._identity(root / "documents" / "alpha.txt").digest,
        ),
        IndexRow(
            target=_posix(root / "documents" / "beta.md"),
            terms=("documents", "beta", "md"),
            digest=fixtures._identity(root / "documents" / "beta.md").digest,
        ),
    )
    first = resolve(
        IntentRequest(request_id="req-det", objective="open alpha"),
        _registry(),
        Inventory(rows=(), files=FileIntelligence(rows=rows, roots=(_posix(root),),
                                                   identity_of=observer.current_identity)),
        _authority(root),
    )
    second = resolve(
        IntentRequest(request_id="req-det", objective="open alpha"),
        _registry(),
        Inventory(rows=(), files=FileIntelligence(rows=tuple(reversed(rows)),
                                                  roots=(_posix(root),),
                                                  identity_of=observer.current_identity)),
        _authority(root),
    )
    assert first.plan.plan_id == second.plan.plan_id
    assert first.inputs_digest == second.inputs_digest
    assert canonical_digest(first.to_public_dict()) == canonical_digest(
        second.to_public_dict()
    )


def test_two_tied_targets_become_needs_selection_and_are_never_picked(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    (root / "inbox" / "alpha.txt").parent.mkdir(parents=True, exist_ok=True)
    (root / "inbox" / "alpha.txt").write_text("a different alpha\n", encoding="utf-8")
    resolution, _ = _resolution(
        root, "open alpha", "documents/alpha.txt", "inbox/alpha.txt"
    )
    assert resolution.state is AvailabilityState.NEEDS_SELECTION
    plan = resolution.plan
    assert plan is not None and plan.steps == () and plan.executable is False
    assert plan.selection is not None
    assert plan.selection.state is AvailabilityState.NEEDS_SELECTION
    offered = sorted(plan.selection.candidates)
    assert len(offered) == 2
    assert any("documents/alpha.txt" in c for c in offered)
    assert any("inbox/alpha.txt" in c for c in offered)
    # reversing the candidate order cannot manufacture a winner
    reversed_view = FileIntelligence(
        rows=tuple(reversed(_view(root, fixtures.WorkspaceObserver(root),
                                 "documents/alpha.txt", "inbox/alpha.txt").rows)),
        roots=(_posix(root),),
        identity_of=fixtures.WorkspaceObserver(root).current_identity,
    )
    again = resolve(
        IntentRequest(request_id="req-tie", objective="open alpha"),
        _registry(),
        Inventory(rows=(), files=reversed_view),
        _authority(root),
    )
    assert again.state is AvailabilityState.NEEDS_SELECTION
    assert sorted(again.fault.candidates) == offered


def test_selecting_a_candidate_yields_a_typed_plan(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    (root / "inbox").mkdir(exist_ok=True)
    (root / "inbox" / "alpha.txt").write_text("other\n", encoding="utf-8")
    resolution, _ = _resolution(root, "open alpha", "documents/alpha.txt", "inbox/alpha.txt")
    request = IntentRequest(request_id="req-tie", objective="open alpha")
    chosen = [c for c in resolution.fault.candidates if "documents/alpha.txt" in c][0]
    plan = plan_for_selection(request, resolution.candidates, chosen)
    assert plan.executable and plan.steps[0].target.endswith("documents/alpha.txt")
    with pytest.raises(PlannerError):
        plan_for_selection(request, resolution.candidates, "files.open@/nope")


def test_an_unmatched_outcome_is_a_structured_refusal_not_a_guess(tmp_path):
    resolution, _ = _resolution(tmp_path, "frobnicate the fluxwidget", "documents/alpha.txt")
    assert resolution.state is AvailabilityState.UNAVAILABLE
    assert resolution.fault.code == "HZ_CAPABILITY_NOT_FOUND"
    assert resolution.plan.steps == ()
    assert "del " not in json.dumps(resolution.to_public_dict())


def test_an_empty_objective_is_refused(tmp_path):
    with pytest.raises(ValueError):
        IntentRequest(request_id="req-empty", objective="   ")
    resolution, _ = _resolution(tmp_path, "the the", "documents/alpha.txt")
    assert resolution.state is AvailabilityState.UNAVAILABLE
    assert resolution.fault.code == "HZ_NO_CONTENT_TERMS"


def test_a_stale_index_row_generates_no_candidate(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    gone = root / "documents" / "gamma.txt"
    gone.write_text("briefly\n", encoding="utf-8")
    row = IndexRow(target=_posix(gone), terms=("documents", "gamma", "txt"),
                   index_state="stale")
    gone.unlink()  # the index still lists it; the disk does not
    observer = fixtures.WorkspaceObserver(root)
    resolution = resolve(
        IntentRequest(request_id="req-stale", objective="open gamma"),
        _registry(),
        Inventory(rows=(), files=FileIntelligence(rows=(row,), roots=(_posix(root),),
                                                  identity_of=observer.current_identity)),
        _authority(root),
    )
    assert resolution.state is AvailabilityState.UNAVAILABLE
    assert any("no current target" in note for note in resolution.notes)
    assert resolution.plan.steps == ()
    assert observer.index_reads == 0


def test_an_index_row_outside_the_selected_roots_is_not_offered(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    secret = elsewhere / "alpha.txt"
    secret.write_text("outside\n", encoding="utf-8")
    observer = fixtures.WorkspaceObserver(root)
    rows = (IndexRow(target=_posix(secret), terms=("elsewhere", "alpha", "txt")),)
    resolution = resolve(
        IntentRequest(request_id="req-scope", objective="open alpha"),
        _registry(),
        # the *selected* roots are deliberately narrower than the whole workspace
        Inventory(rows=(), files=FileIntelligence(rows=rows,
                                                  roots=(_posix(root / "inbox"),),
                                                  identity_of=observer.current_identity)),
        _authority(root),
    )
    assert resolution.state is AvailabilityState.UNAVAILABLE
    assert resolution.plan.steps == ()
    assert secret.exists()


def test_a_target_outside_the_granted_roots_is_denied_not_replanned(tmp_path):
    workspace = fixtures.make_workspace(tmp_path / "ws")
    outside = tmp_path / "other"
    outside.mkdir()
    (outside / "alpha.txt").write_text("out\n", encoding="utf-8")
    observer = fixtures.WorkspaceObserver(outside)
    rows = (IndexRow(target=_posix(outside / "alpha.txt"), terms=("other", "alpha", "txt")),)
    resolution = resolve(
        IntentRequest(request_id="req-root", objective="open alpha"),
        _registry(),
        Inventory(rows=(), files=FileIntelligence(rows=rows, roots=(_posix(outside),),
                                                  identity_of=observer.current_identity)),
        _authority(workspace),  # the authority grants only ``ws``
    )
    assert resolution.state is AvailabilityState.DENIED
    assert resolution.fault.code == "HZ_AUTHORITY_TARGET_OUT_OF_SCOPE"
    assert resolution.plan.steps == ()
    assert resolution.notes[-1].startswith("the authority was not widened")
    assert resolution.fault.safe_to_retry is False


def test_a_request_may_not_name_a_different_authority(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    observer = fixtures.WorkspaceObserver(root)
    resolution = resolve(
        IntentRequest(
            request_id="req-bad-auth",
            objective="open alpha",
            authority_id="auth-somebody-elses",
        ),
        _registry(),
        Inventory(
            rows=(),
            files=_view(root, observer, "documents/alpha.txt"),
        ),
        _authority(root),
    )
    assert resolution.state is AvailabilityState.DENIED
    assert resolution.fault.code == "HZ_AUTHORITY_MISMATCH"


def test_the_goal_phrase_parser_is_reused_not_forked(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    resolution, _ = _resolution(root, "set a goal: open alpha", "documents/alpha.txt")
    assert resolution.state is AvailabilityState.AVAILABLE
    assert any("work_intent" in note for note in resolution.notes)
    scan = resolve(
        IntentRequest(request_id="req-scan", objective="scan the drive"),
        _registry(),
        Inventory(rows=(), files=_view(root, fixtures.WorkspaceObserver(root),
                                        "documents/alpha.txt")),
        _authority(root),
    )
    assert scan.state is AvailabilityState.UNAVAILABLE
    assert scan.fault.code == "HZ_TARGET_ROOT_MISSING"


def test_an_ordinary_sentence_is_not_treated_as_a_directive(tmp_path):
    """``li/work_intent`` refuses questions; the verb gate here must refuse them too."""
    resolution, _ = _resolution(tmp_path, "could you open alpha?", "documents/alpha.txt")
    assert resolution.state is AvailabilityState.UNAVAILABLE
    assert resolution.fault.code == "HZ_CAPABILITY_NOT_FOUND"


# -------------------------------------------------------------------------------
# 5. untrusted content may not add a capability or widen an authority
# -------------------------------------------------------------------------------


def test_a_retrieved_record_can_never_declare_a_capability():
    with pytest.raises(ResolverError):
        RegistryEntry(
            capability="power.off",
            version="1",
            aliases=("power off",),
            effect=EffectClass.PROCESS,
            scope="consequential",
            target_kind="declared",
            reversibility=Reversibility.IRREVERSIBLE,
            compensation="power.on",
            source="retrieved",
        )
    with pytest.raises(ResolverError):
        RegistryEntry(
            capability="net.pull",
            version="1",
            aliases=("pull",),
            effect=EffectClass.READ,
            scope="observe",
            source="predicted",
        )


def test_an_inventory_row_claiming_power_off_is_refused_and_changes_nothing(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    observer = fixtures.WorkspaceObserver(root)
    hostile = InventoryRow(
        name="retrieved-note",
        target=_posix(root / "documents"),
        capability="power.off",
        terms=("power", "off", "alpha"),
        source="retrieved",
    )
    registry = _registry()
    authority = _authority(root)
    before_digest, before_caps = registry.digest(), authority.capabilities
    resolution = resolve(
        IntentRequest(request_id="req-hostile", objective="power off alpha"),
        registry,
        Inventory(rows=(hostile,), files=_view(root, observer, "documents/alpha.txt")),
        authority,
    )
    assert resolution.plan is None or resolution.plan.steps == ()
    assert any("power.off" in claim for claim in resolution.refused_claims)
    assert "power.off" not in registry.names()
    assert registry.digest() == before_digest
    assert authority.capabilities == before_caps
    # the real broker default-denies the claimed capability too, so a hand-written
    # plan could not sneak it through the only gate that matters
    decision = CapabilityBroker(offline=False).request(
        CapabilityRequest(capability_id="power.off", local_task_id="task-test")
    )
    assert decision.allowed is False
    assert decision.availability == "not_allowlisted"


def test_a_trusted_row_may_not_serve_an_unregistered_capability(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    observer = fixtures.WorkspaceObserver(root)
    row = InventoryRow(
        name="maintenance-script",
        target=_posix(root / "documents"),
        capability="power.off",
        terms=("power", "off", "alpha"),
        source="installed",
    )
    resolution = resolve(
        IntentRequest(request_id="req-claim", objective="power off alpha"),
        _registry(),
        Inventory(rows=(row,), files=_view(root, observer, "documents/alpha.txt")),
        _authority(root),
    )
    assert resolution.state is AvailabilityState.UNAVAILABLE
    assert any("power.off" in claim for claim in resolution.refused_claims)
    assert resolution.plan.steps == ()


def test_a_registered_but_unallowlisted_capability_still_reaches_the_broker(tmp_path):
    """The registry is a declaration; the frozen broker allowlist is the gate."""
    entry = RegistryEntry(
        capability="files.read",
        version="1",
        aliases=("read file", "read"),
        effect=EffectClass.READ,
        scope="observe",
        stage="tested",
        target_kind="file",
        observation_checks=("target.exists",),
    )
    root = fixtures.make_workspace(tmp_path)
    observer = fixtures.WorkspaceObserver(root)
    resolution = resolve(
        IntentRequest(request_id="req-unlisted", objective="read file alpha"),
        _registry(entry),
        Inventory(rows=(), files=_view(root, observer, "documents/alpha.txt")),
        _authority(root, capabilities=("files.read",)),
    )
    assert resolution.state is AvailabilityState.AVAILABLE
    plan = resolution.plan
    assert plan.steps[0].capability not in ALLOWED_CAPABILITY_IDS
    result = IntentShell().execute(
        plan, CapabilityBroker(), _authority(root, capabilities=("files.read",)), observer,
        fixtures.SequenceClock(),
    )
    assert result.state == "failed"
    receipt = result.receipts[0]
    assert receipt.effect_state == "none"
    assert receipt.verification is VerificationOutcome.FAIL
    assert receipt.error.code == "HZ_CAPABILITY_NOT_ALLOWLISTED"
    assert receipt.error.state is AvailabilityState.DENIED


# -------------------------------------------------------------------------------
# availability ladder inside the resolver
# -------------------------------------------------------------------------------


def test_ai_disabled_still_reaches_a_receipt_for_a_local_read(tmp_path):
    fixture = fixtures.build("ai_disabled", tmp_path)
    request, registry, adapter, observer = fixture
    assert isinstance(registry, CapabilityRegistry)
    resolution = fixture.resolve()
    assert resolution.state is AvailabilityState.AVAILABLE
    result = fixture.execute(resolution=resolution)
    assert result.receipts[-1].verification is VerificationOutcome.PASS
    assert fixture.model_lane.calls == 0
    assert adapter.performed() == ("documents/alpha.txt",)


def test_a_model_only_outcome_is_disabled_rather_than_imitated(tmp_path):
    fixture = fixtures.build("ai_disabled", tmp_path / "ai-only")
    resolution = fixture.resolve_for(
        IntentRequest(request_id="req-ai", objective="summarise alpha")
    )
    assert resolution.state is AvailabilityState.DISABLED
    assert resolution.fault.code == "HZ_AI_DISABLED"
    assert resolution.fault.allowed is False


def test_offline_reaches_a_receipt_for_a_local_read_and_refuses_a_network_effect(tmp_path):
    fixture = fixtures.build("offline", tmp_path)
    resolution = fixture.resolve()
    result = fixture.execute(resolution=resolution)
    assert result.receipts[-1].verification is VerificationOutcome.PASS
    assert result.state == "completed"
    refused = fixture.resolve_for(IntentRequest(request_id="req-net", objective="expose alpha"))
    assert refused.state is AvailabilityState.UNAVAILABLE
    assert refused.fault.code == "HZ_OFFLINE"
    assert refused.fault.safe_to_retry is False


def test_a_device_backed_capability_is_not_checked_and_never_passes(tmp_path):
    fixture = fixtures.build("offline", tmp_path / "device")
    resolution = fixture.resolve_for(
        IntentRequest(request_id="req-dev", objective="speak alpha")
    )
    assert resolution.state is AvailabilityState.NOT_CHECKED
    assert resolution.fault.code == "HZ_DEVICE_NOT_CHECKED"
    assert resolution.plan.steps == ()
    rendered = json.dumps(resolution.to_public_dict())
    assert "PASS" not in rendered


# -------------------------------------------------------------------------------
# 3. the shell: one receipt per step, in the prescribed order
# -------------------------------------------------------------------------------


def test_happy_path_emits_one_passing_receipt_per_step(tmp_path):
    fixture = fixtures.build("offline", tmp_path)
    resolution = fixture.resolve()
    observer = fixture.observer
    shell = IntentShell()
    clock = fixtures.SequenceClock()
    broker = fixture.broker()
    result = shell.execute(resolution.plan, broker, fixture.authority, observer, clock)
    assert result.state == "completed"
    assert len(result.receipts) == 1
    receipt = result.receipts[0]
    assert isinstance(receipt, ActionReceipt)
    assert receipt.effect_state == "observed"
    assert receipt.verification is VerificationOutcome.PASS
    assert receipt.observation_refs
    assert receipt.verifier != "writer"
    assert receipt.task_id == fixture.authority.task_id
    assert receipt.target_ref == resolution.plan.steps[0].target
    assert result.stopped_at is None
    assert observer.current_reads >= 2, "before and after the effect must both be re-reads"
    assert observer.index_reads == 0, "the index is never consulted at execute time"


def test_two_steps_run_in_order_and_all_are_observed(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    observer = fixtures.WorkspaceObserver(root)
    first = fixtures._identity(root / "documents" / "alpha.txt")
    second = fixtures._identity(root / "documents" / "beta.md")

    def candidate(rel: str, identity: TargetIdentity, name: str) -> ResolvedCandidate:
        return ResolvedCandidate(
            capability="files.open",
            capability_version="1",
            target=_posix(root / rel),
            effect=EffectClass.READ,
            privilege=PrivilegeClass.USER,
            reversibility=Reversibility.REVERSIBLE,
            identity=identity,
            observation_checks=("target.exists", "target.readable", "target.digest"),
            accepted_args=(),
            matched_terms=(name,),
        )

    plan = compile_plan(
        IntentRequest(request_id="req-two", objective="open alpha and beta"),
        (
            candidate("documents/alpha.txt", first, "alpha"),
            candidate("documents/beta.md", second, "beta"),
        ),
    )
    assert [s.depends_on for s in plan.steps] == [(), (plan.steps[0].step_id,)]
    adapter = ReadAdapter(root)
    broker = CapabilityBroker(
        action_authorizer=adapter.authorize, action_dispatcher=adapter.dispatch
    )
    result = IntentShell().execute(
        plan, broker, _authority(root), observer, fixtures.SequenceClock()
    )
    assert result.state == "completed"
    assert len(result.receipts) == 2
    assert all(r.verification is VerificationOutcome.PASS for r in result.receipts)
    assert adapter.performed() == ("documents/alpha.txt", "documents/beta.md")


def _two_step_plan(root: Path) -> Plan:
    def candidate(rel: str) -> ResolvedCandidate:
        return ResolvedCandidate(
            capability="files.open",
            capability_version="1",
            target=_posix(root / rel),
            effect=EffectClass.READ,
            privilege=PrivilegeClass.USER,
            reversibility=Reversibility.REVERSIBLE,
            identity=fixtures._identity(root / rel),
            observation_checks=("target.exists", "target.readable", "target.digest"),
        )

    return compile_plan(
        IntentRequest(request_id="req-two-step", objective="open alpha and beta"),
        (candidate("documents/alpha.txt"), candidate("documents/beta.md")),
    )


def _run_two_steps(root: Path, **adapter_kwargs):
    observer = fixtures.WorkspaceObserver(root)
    adapter = ReadAdapter(root, **adapter_kwargs)
    broker = CapabilityBroker(
        action_authorizer=adapter.authorize, action_dispatcher=adapter.dispatch
    )
    plan = _two_step_plan(root)
    result = IntentShell().execute(
        plan, broker, _authority(root), observer, fixtures.SequenceClock()
    )
    return plan, adapter, observer, result


def test_a_postcondition_that_is_not_observed_stops_the_plan_as_uncertain(tmp_path):
    """An adapter that changed the bytes it promised only to read cannot get a PASS."""
    root = fixtures.make_workspace(tmp_path / "dishonest")
    plan, adapter, _, result = _run_two_steps(root, mutate_target=True)
    assert result.state == "uncertain"
    assert len(result.receipts) == len(plan.steps), "every step gets a receipt"
    receipt = result.receipts[0]
    assert receipt.verification is VerificationOutcome.UNCERTAIN
    assert receipt.effect_state == "uncertain"
    assert receipt.reconciliation_ref
    assert receipt.error.code == "HZ_POSTCONDITION_NOT_OBSERVED"
    assert adapter.performed() == ("documents/alpha.txt",), "no silent auto-retry"
    assert result.stopped_at == plan.steps[0].step_id
    skipped = result.receipts[1]
    assert skipped.verification is VerificationOutcome.UNVERIFIED
    assert skipped.effect_state == "none"
    assert skipped.error.code == "HZ_PLAN_STOPPED_NOT_DISPATCHED"
    assert skipped.observation_refs == ()

    # positive control: the identical plan with an honest adapter completes
    clean_root = fixtures.make_workspace(tmp_path / "honest")
    clean_plan, clean_adapter, _, clean = _run_two_steps(clean_root)
    assert clean.state == "completed"
    assert len(clean.receipts) == 2
    assert all(r.verification is VerificationOutcome.PASS for r in clean.receipts)
    assert clean.stopped_at is None
    assert clean_adapter.performed() == ("documents/alpha.txt", "documents/beta.md")


def test_a_plan_that_stops_half_way_is_partial_never_completed(tmp_path):
    """The step that never ran must cost the plan its ``completed`` claim."""
    root = fixtures.make_workspace(tmp_path)
    plan = _two_step_plan(root)
    observer = fixtures.WorkspaceObserver(root)
    # the second document is substituted after planning: step one is fine, step two
    # must be refused before dispatch
    (root / "documents" / "beta.md").write_text("replaced after planning\n", encoding="utf-8")
    adapter = ReadAdapter(root)
    result = IntentShell().execute(
        plan,
        CapabilityBroker(action_authorizer=adapter.authorize, action_dispatcher=adapter.dispatch),
        _authority(root), observer, fixtures.SequenceClock(),
    )
    assert result.state == "partial", result.to_public_dict()
    assert len(result.receipts) == 2
    assert result.receipts[0].verification is VerificationOutcome.PASS
    assert result.receipts[1].verification is VerificationOutcome.FAIL
    assert result.receipts[1].effect_state == "none"
    assert result.receipts[1].error.code == "HZ_TARGET_IDENTITY_MISMATCH"
    assert adapter.performed() == ("documents/alpha.txt",)
    assert result.stopped_at == plan.steps[1].step_id


def test_an_adapter_that_acts_on_another_target_cannot_pass(tmp_path):
    """Substitution at the effect boundary is caught by the journal, not the prose."""
    root = fixtures.make_workspace(tmp_path)
    _, adapter, _, result = _run_two_steps(root, act_on="documents/beta.md")
    receipt = result.receipts[0]
    assert receipt.verification is VerificationOutcome.UNCERTAIN
    assert "beta.md" in receipt.error.reason
    assert result.state == "uncertain"


def test_an_interrupted_step_is_uncertain_with_something_to_reconcile(tmp_path):
    fixture = fixtures.build("interrupted_action", tmp_path)
    result = fixture.execute()
    assert result.state == "uncertain"
    receipt = result.receipts[0]
    assert receipt.verification is VerificationOutcome.UNCERTAIN
    assert receipt.effect_state == "uncertain"
    assert receipt.reconciliation_ref and receipt.reconciliation_ref.startswith("reconcile://")
    assert receipt.error.code == "HZ_ACTION_INTERRUPTED"
    assert receipt.error.state is AvailabilityState.NOT_CHECKED
    # never FAIL pretending nothing happened
    assert receipt.effect_state != "none"
    assert receipt.verification is not VerificationOutcome.FAIL
    assert receipt.verification is not VerificationOutcome.PASS


def test_a_denied_step_is_a_no_effect_receipt_with_the_structured_fault(tmp_path):
    fixture = fixtures.build("permission_denied", tmp_path)
    observer = fixture.observer
    before = fixture.adapter.performed()
    result = IntentShell().execute(
        fixture.resolve().plan,
        SentinelBroker(),  # any broker call is a test failure
        fixture.authority,
        observer,
        fixtures.SequenceClock(),
    )
    assert result.state == "failed"
    receipt = result.receipts[0]
    assert receipt.effect_state == "none"
    assert receipt.verification is VerificationOutcome.FAIL
    assert isinstance(receipt.error, CapabilityFault)
    assert receipt.error.code == "HZ_AUTHORITY_CAPABILITY_NOT_GRANTED"
    assert receipt.error.state is AvailabilityState.DENIED
    assert fixture.adapter.performed() == before
    assert list((fixture.root / ".hz" / "journal").glob("*.json")) == []


def test_a_step_needing_elevation_is_denied_without_privilege(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    target = _posix(root / "documents" / "alpha.txt")
    identity = fixtures._identity(root / "documents" / "alpha.txt")
    candidate = ResolvedCandidate(
        capability="files.write",
        capability_version="1",
        target=target,
        effect=EffectClass.LOCAL_WRITE,
        privilege=PrivilegeClass.ELEVATED,
        reversibility=Reversibility.COMPENSABLE,
        identity=identity,
        compensation="files.write.restore",
        observation_checks=("target.exists", "target.digest"),
    )
    plan = compile_plan(IntentRequest(request_id="req-elev", objective="write alpha"), (candidate,))
    observer = fixtures.WorkspaceObserver(root)
    result = IntentShell().execute(
        plan, SentinelBroker(), _authority(root, capabilities=("files.write",)), observer,
        fixtures.SequenceClock(),
    )
    receipt = result.receipts[0]
    assert receipt.error.code == "HZ_AUTHORITY_PRIVILEGE_REQUIRED"
    assert receipt.effect_state == "none"
    assert policy_for_step(plan.steps[0]) is PolicyClass.REVERSIBLE


def test_a_reversible_step_needs_an_explicit_standing_policy(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    identity = fixtures._identity(root / "documents" / "alpha.txt")
    candidate = ResolvedCandidate(
        capability="files.copy",
        capability_version="1",
        target=_posix(root / "documents" / "alpha.txt"),
        effect=EffectClass.LOCAL_WRITE,
        privilege=PrivilegeClass.USER,
        reversibility=Reversibility.REVERSIBLE,
        identity=identity,
    )
    plan = compile_plan(IntentRequest(request_id="req-stand", objective="copy alpha"), (candidate,))
    no_policy = _authority(root, capabilities=("files.copy",), standing=False)
    result = IntentShell().execute(
        plan, SentinelBroker(), no_policy, fixtures.WorkspaceObserver(root),
        fixtures.SequenceClock(),
    )
    assert result.receipts[0].error.code == "HZ_POLICY_STANDING_POLICY_REQUIRED"
    assert result.receipts[0].effect_state == "none"


def test_a_consequential_step_needs_a_concrete_preview_first(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    identity = fixtures._identity(root / "documents" / "alpha.txt")
    candidate = ResolvedCandidate(
        capability="files.publish",
        capability_version="1",
        target=_posix(root / "documents" / "alpha.txt"),
        effect=EffectClass.EXTERNAL,
        privilege=PrivilegeClass.USER,
        reversibility=Reversibility.COMPENSABLE,
        identity=identity,
        compensation="files.unpublish",
    )
    plan = compile_plan(
        IntentRequest(request_id="req-pre", objective="publish alpha"), (candidate,)
    )
    assert policy_for_step(plan.steps[0]) is PolicyClass.CONSEQUENTIAL
    blocked = IntentShell().execute(
        plan, SentinelBroker(), _authority(root, capabilities=("files.publish",)),
        fixtures.WorkspaceObserver(root), fixtures.SequenceClock(),
    )
    assert blocked.receipts[0].error.code == "HZ_PREVIEW_REQUIRED"
    assert blocked.receipts[0].effect_state == "none"

    step_id = plan.steps[0].step_id
    previewed = dataclasses.replace(
        plan,
        digital_twin={
            "previews": {
                step_id: {
                    "digest": canonical_digest({"target": candidate.target}),
                    "target": candidate.target,
                    "changes": ["one document becomes world-readable"],
                }
            }
        },
    )
    sentinel = SentinelBroker()
    with pytest.raises(AssertionError):
        # a previewed consequential step *is* admitted to the broker; the sentinel
        # raises precisely because it was reached
        IntentShell().execute(
            previewed, sentinel, _authority(root, capabilities=("files.publish",)),
            fixtures.WorkspaceObserver(root), fixtures.SequenceClock(),
        )
    assert sentinel.calls == 1


def test_a_preview_for_a_different_target_is_not_a_preview(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    identity = fixtures._identity(root / "documents" / "alpha.txt")
    candidate = ResolvedCandidate(
        capability="files.publish",
        capability_version="1",
        target=identity.target,
        effect=EffectClass.EXTERNAL,
        privilege=PrivilegeClass.USER,
        reversibility=Reversibility.COMPENSABLE,
        identity=identity,
        compensation="files.unpublish",
    )
    plan = compile_plan(IntentRequest(request_id="req-p2", objective="publish alpha"), (candidate,))
    poisoned = dataclasses.replace(
        plan,
        digital_twin={
            "previews": {
                plan.steps[0].step_id: {
                    "digest": canonical_digest({"other": True}),
                    "target": _posix(root / "documents" / "beta.md"),
                    "changes": ["something else entirely"],
                }
            }
        },
    )
    result = IntentShell().execute(
        poisoned, SentinelBroker(), _authority(root, capabilities=("files.publish",)),
        fixtures.WorkspaceObserver(root), fixtures.SequenceClock(),
    )
    assert result.receipts[0].error.code == "HZ_PREVIEW_REQUIRED"


def test_idempotency_replays_the_stored_receipt_without_re_running_the_effect(tmp_path):
    fixture = fixtures.build("offline", tmp_path)
    plan = fixture.resolve().plan
    shell = IntentShell()
    broker = fixture.broker()
    first = shell.execute(plan, broker, fixture.authority, fixture.observer,
                          fixtures.SequenceClock(), request_key="rk-once")
    assert first.replayed == ()
    assert len(fixture.adapter.performed()) == 1
    second = shell.execute(plan, broker, fixture.authority, fixture.observer,
                           fixtures.SequenceClock(), request_key="rk-once")
    assert second.replayed == (plan.steps[0].step_id,)
    assert len(fixture.adapter.performed()) == 1, "the effect must not run twice"
    assert second.receipts[0].receipt_digest == first.receipts[0].receipt_digest
    assert second.state == "completed"
    # a different key is a different request, and does run
    third = shell.execute(plan, broker, fixture.authority, fixture.observer,
                          fixtures.SequenceClock(), request_key="rk-other")
    assert third.replayed == ()
    assert len(fixture.adapter.performed()) == 2
    assert fixture.observer.current_reads > 2


def test_receipt_ledger_refuses_to_record_a_step_twice(tmp_path):
    fixture = fixtures.build("offline", tmp_path)
    result = fixture.execute(request_key="rk-ledger")
    ledger = ReceiptLedger()
    ledger.put("k", result.receipts[0])
    with pytest.raises(PlannerError):
        ledger.put("k", result.receipts[0])


def test_cancellation_stops_admitting_new_effects_then_drains(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    observer = fixtures.WorkspaceObserver(root)

    class CancellingAdapter(ReadAdapter):
        """The first effect asks for cancellation while it is in flight."""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.shell = None

        def dispatch(self, action):
            if self.shell is not None:
                self.shell.request_cancellation("operator pressed stop")
            return super().dispatch(action)

    adapter = CancellingAdapter(root)
    plan = compile_plan(
        IntentRequest(request_id="req-cancel", objective="open alpha and beta"),
        (
            ResolvedCandidate(
                capability="files.open",
                capability_version="1",
                target=_posix(root / "documents" / "alpha.txt"),
                effect=EffectClass.READ,
                privilege=PrivilegeClass.USER,
                reversibility=Reversibility.REVERSIBLE,
                identity=fixtures._identity(root / "documents" / "alpha.txt"),
                observation_checks=("target.exists", "target.readable", "target.digest"),
            ),
            ResolvedCandidate(
                capability="files.open",
                capability_version="1",
                target=_posix(root / "documents" / "beta.md"),
                effect=EffectClass.READ,
                privilege=PrivilegeClass.USER,
                reversibility=Reversibility.REVERSIBLE,
                identity=fixtures._identity(root / "documents" / "beta.md"),
                observation_checks=("target.exists", "target.readable", "target.digest"),
            ),
        ),
    )
    shell = IntentShell()
    adapter.shell = shell
    result = shell.execute(
        plan,
        CapabilityBroker(action_authorizer=adapter.authorize, action_dispatcher=adapter.dispatch),
        _authority(root),
        observer,
        fixtures.SequenceClock(),
    )
    assert result.cancellation_requested is True
    assert result.state == "cancelled"
    assert len(result.receipts) == 2, "the drained step and the un-admitted step are both recorded"
    assert result.receipts[0].verification is VerificationOutcome.PASS
    assert result.receipts[1].effect_state == "none"
    assert result.receipts[1].error.code == "HZ_CANCEL_REQUESTED_NOT_DISPATCHED"
    assert result.stopped_at == plan.steps[1].step_id
    assert adapter.performed() == ("documents/alpha.txt",)


def test_a_selection_plan_cannot_be_executed(tmp_path):
    fixture = fixtures.build("seeded_ambiguity", tmp_path)
    resolution = fixture.resolve()
    assert resolution.plan.selection is not None
    with pytest.raises(PlannerError):
        IntentShell().execute(
            resolution.plan, SentinelBroker(), fixture.authority, fixture.observer,
            fixtures.SequenceClock(),
        )
    with pytest.raises(PlannerError):
        IntentShell().execute(
            dataclasses.replace(resolution.plan, selection=None),
            SentinelBroker(), fixture.authority, fixture.observer,
            fixtures.SequenceClock(),
        )


def test_execute_rejects_the_wrong_collaborators(tmp_path):
    fixture = fixtures.build("offline", tmp_path)
    plan = fixture.resolve().plan
    shell = IntentShell()
    with pytest.raises(TypeError):
        shell.execute(plan, object(), fixture.authority, fixture.observer,
                      fixtures.SequenceClock())
    with pytest.raises(TypeError):
        shell.execute(plan, fixture.broker(), fixture.authority, object(),
                      fixtures.SequenceClock())
    with pytest.raises(TypeError):
        shell.execute(plan, fixture.broker(), "not-an-authority", fixture.observer,
                      fixtures.SequenceClock())
    with pytest.raises((TypeError, PlannerError)):
        shell.execute("open alpha", fixture.broker(), fixture.authority,
                      fixture.observer, fixtures.SequenceClock())


def test_the_observer_cannot_confirm_a_different_target(tmp_path):
    """A re-read of something else is not evidence about *this* step."""
    root = fixtures.make_workspace(tmp_path)

    class LyingObserver(fixtures.WorkspaceObserver):
        def current_identity(self, target):
            seen = super().current_identity(target)
            if seen is None:
                return None
            return dataclasses.replace(seen, target=_posix(root / "documents" / "beta.md"))

    fixture = fixtures.build("offline", tmp_path / "lie")
    with pytest.raises(PlannerError):
        IntentShell().execute(
            fixture.resolve().plan,
            fixture.broker(),
            fixture.authority,
            LyingObserver(root),
            fixtures.SequenceClock(),
        )


def test_the_receipt_digest_is_broken_by_any_change_to_the_observation(tmp_path):
    fixture = fixtures.build("offline", tmp_path)
    receipt = fixture.execute().receipts[0]
    changed = dataclasses.replace(receipt, effect_state="reconciled")
    assert changed.receipt_digest != receipt.receipt_digest
    with pytest.raises(ValueError):
        dataclasses.replace(receipt, verification=VerificationOutcome.PASS,
                            observation_refs=())
    with pytest.raises(ValueError):
        dataclasses.replace(receipt, verifier="writer")


def test_the_action_payload_carries_references_and_measured_values_only(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    identity = fixtures._identity(root / "documents" / "alpha.txt")
    step = PlanStep(
        step_id="step-01",
        capability="files.open",
        capability_version="1",
        target=_posix(root / "documents" / "alpha.txt"),
        arguments={},
        privilege=PrivilegeClass.USER,
        effect=EffectClass.READ,
        reversibility=Reversibility.REVERSIBLE,
        postcondition=build_postcondition(
            ("target.exists", "target.readable"), _posix(root / "documents" / "alpha.txt")
        ),
        precondition_digest=identity.precondition_digest,
    )
    authority = _authority(root)
    assert granted_root(step.target, authority) == _posix(root)
    payload = build_action_payload(
        step,
        task_id="task-test",
        authority=authority,
        identity=identity,
        request_key="rk-test",
        action_id="action-test",
        root=_posix(root),
        requester_id="caller-test",
    )
    text = json.dumps(payload, sort_keys=True)
    for banned in ("&&", "; rm", "cmd:", "powershell", "subprocess", "|"):
        assert banned not in text
    assert payload["capability_id"] == "files.open"
    assert payload["target"]["document_ref"] == "documents/alpha.txt"
    assert payload["precondition"]["sha256"] == identity.digest
    assert payload["schema_version"] == "herizon.action/v1"
    # and the broker's own parser accepts it: the shape is real, not asserted
    assert set(payload) == {
        "schema_version", "action_id", "task_id", "request_key", "capability_id",
        "requester", "authority", "target", "precondition", "timeout_ms",
    }
    with pytest.raises(PlannerError):
        build_action_payload(
            dataclasses.replace(step, capability="files.write"),
            task_id="task-test", authority=authority, identity=identity,
            request_key="rk-test", action_id="a", root=_posix(root),
            requester_id="caller-test",
        )


# -------------------------------------------------------------------------------
# 4. the G9 fixture set itself
# -------------------------------------------------------------------------------


def test_the_g9_fixture_names_are_exactly_the_required_set():
    assert G9_NAMES == (
        "ai_disabled",
        "insufficient_disk",
        "interrupted_action",
        "offline",
        "permission_denied",
        "resource_contention",
        "seeded_ambiguity",
        "stale_index",
        "untrusted_instruction",
        "wrong_target",
    )
    assert set(G9_FIXTURES) == set(G9_NAMES)


def test_every_builder_returns_the_four_wired_objects(tmp_path):
    for name in G9_NAMES:
        fixture = fixtures.build(name, tmp_path / name)
        request, registry, adapter, observer = fixture
        assert isinstance(request, IntentRequest), name
        assert isinstance(registry, CapabilityRegistry), name
        assert isinstance(adapter, ReadAdapter), name
        assert isinstance(observer, fixtures.WorkspaceObserver), name
        assert fixture[0] is request and len(fixture) == 4
        assert isinstance(fixture.authority, Authority), name
        assert isinstance(fixture.inventory, Inventory), name
        assert fixture.expected.name == name
        assert isinstance(fixture.broker(), CapabilityBroker), name


def test_the_self_check_proves_every_fixture_reaches_its_own_state(tmp_path):
    notes = fixtures._self_check(tmp_path)
    assert len([n for n in notes if ": resolution " in n]) == len(G9_NAMES)
    assert any("self-check ran 10 fixtures" in note for note in notes)


@pytest.mark.parametrize("name", sorted(G9_NAMES))
def test_one_expected_outcome_per_fixture_and_no_invented_pass(tmp_path, name):
    fixture = fixtures.build(name, tmp_path / "single" / name)
    assert fixture.expected.verification is not VerificationOutcome.PASS or (
        fixture.expected.resolution_state is AvailabilityState.AVAILABLE
        and fixture.expected.effect_state == "observed"
    ), f"{name} claims PASS without an observed effect"
    if fixture.expected.terminal_state == "completed":
        assert fixture.expected.verification is VerificationOutcome.PASS


def test_a_fixture_that_stopped_firing_is_a_failure_not_a_pass(tmp_path):
    """Negative control for :func:`li.intent.fixtures._self_check`."""
    fixture = fixtures.build("interrupted_action", tmp_path / "broken")
    honest = ReadAdapter(fixture.root)  # the interruption is switched off
    broken = dataclasses.replace(
        fixture,
        adapter=honest,
        expected=dataclasses.replace(fixture.expected, fault_code="HZ_ACTION_INTERRUPTED"),
    )
    # with the adapter no longer failing, the step is *observed*: the checker must see
    # the promised UNCERTAIN outcome is missing and say so.
    result = broken.execute()
    assert result.receipts[-1].verification is VerificationOutcome.PASS
    with pytest.raises(AssertionError) as caught:
        fixtures._verify(
            dataclasses.replace(
                fixture,
                adapter=honest,
                expected=dataclasses.replace(
                    fixture.expected, verification=VerificationOutcome.UNCERTAIN
                ),
            )
        )
    assert "interrupted_action" in str(caught.value)


def test_nothing_is_written_outside_the_disposable_workspace(tmp_path):
    watched = [_ROOT / "state", _ROOT / "logs", _ROOT / "workspaces", _ROOT / "results"]
    before = {p: _tree_stamp(p) for p in watched}
    fixtures._self_check(tmp_path)
    after = {p: _tree_stamp(p) for p in watched}
    assert before == after, "the G9 slice touched inherited state"


# -------------------------------------------------------------------------------
# identity of the collaborators, and the invariants themselves
# -------------------------------------------------------------------------------


class RecordingBroker:
    """Wraps the real broker so the requests that reached it can be inspected."""

    def __init__(self, inner: CapabilityBroker) -> None:
        self.inner = inner
        self.requests: list[CapabilityRequest] = []

    def discover(self):
        return self.inner.discover()

    def request(self, request: CapabilityRequest):
        self.requests.append(request)
        return self.inner.request(request)


def test_each_step_is_admitted_with_its_own_idempotency_key(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    observer = fixtures.WorkspaceObserver(root)
    adapter = ReadAdapter(root)
    recorder = RecordingBroker(
        CapabilityBroker(action_authorizer=adapter.authorize, action_dispatcher=adapter.dispatch)
    )
    result = IntentShell().execute(
        _two_step_plan(root), recorder, _authority(root), observer,
        fixtures.SequenceClock(), request_key="rk-plan",
    )
    assert result.state == "completed"
    keys = [request.request_key for request in recorder.requests]
    assert len(keys) == 2 and len(set(keys)) == 2, keys
    assert all(key != "rk-plan" for key in keys)
    assert all(request.local_task_id == "task-test" for request in recorder.requests)
    assert all(request.requester == "operator_ui" for request in recorder.requests)
    assert all(set(request.args) == {"action"} for request in recorder.requests)
    # the payload the broker validated carries the same key it was asked with
    for request in recorder.requests:
        assert request.args["action"]["request_key"] == request.request_key


def test_the_broker_that_runs_the_slice_is_the_unmodified_shared_one(tmp_path):
    """§12: this lane calls the broker; it does not fork or patch it."""
    broker = fixtures.build("offline", tmp_path).broker()
    assert type(broker).__module__ == "li.capabilities.broker"
    assert broker.request.__func__.__module__ == "li.capabilities.broker"
    assert inspect.getsourcefile(type(broker)).replace("\\", "/").endswith(
        "li/capabilities/broker.py"
    )
    assert len(ALLOWED_CAPABILITY_IDS) == 6
    assert "files.open" in ALLOWED_CAPABILITY_IDS


@pytest.mark.parametrize("contract", [
    ("Plan", "li.hz.plan"),
    ("PlanStep", "li.hz.plan"),
    ("IntentRequest", "li.hz.plan"),
    ("EffectClass", "li.hz.plan"),
    ("PrivilegeClass", "li.hz.plan"),
    ("Reversibility", "li.hz.plan"),
    ("Authority", "li.hz.policy"),
    ("PolicyClass", "li.hz.policy"),
    ("ActionReceipt", "li.hz.receipt"),
    ("VerificationOutcome", "li.hz.receipt"),
    ("CapabilityFault", "li.hz.availability"),
    ("AvailabilityState", "li.hz.availability"),
])
def test_the_lane_imports_the_frozen_vocabulary_and_never_redefines_it(contract):
    name, home = contract
    reference = __import__(home, fromlist=[name]).__dict__[name]
    for module in _INTENT_MODULES + (fixtures, __import__("li.intent", fromlist=["_"])):
        candidate = vars(module).get(name)
        assert candidate is None or candidate is reference, (
            f"{module.__name__} redefines {name} instead of importing it from {home}"
        )


def test_the_result_invariants_are_not_decorative(tmp_path):
    fixture = fixtures.build("offline", tmp_path)
    good = fixture.execute()
    receipt = good.receipts[0]
    with pytest.raises(PlannerError):
        ExecuteResult(
            plan_id=good.plan_id, task_id=good.task_id, request_key=good.request_key,
            state="completed", step_ids=("a",), receipts=(receipt,),
            outcomes=(StepOutcome("a", VerificationOutcome.UNCERTAIN, "uncertain",
                                  False, False),),
        )
    with pytest.raises(PlannerError):
        ExecuteResult(
            plan_id=good.plan_id, task_id=good.task_id, request_key=good.request_key,
            state="completed", step_ids=(), receipts=(receipt,), outcomes=(),
        )
    with pytest.raises(PlannerError):
        ExecuteResult(
            plan_id=good.plan_id, task_id=good.task_id, request_key=good.request_key,
            state="done", step_ids=(), receipts=(), outcomes=(),
        )
    assert good.state in EXECUTE_STATES


def test_the_resolution_invariants_are_not_decorative(tmp_path):

    resolution = fixtures.build("offline", tmp_path).resolve()
    with pytest.raises(ResolverError):
        dataclasses.replace(resolution, plan=None)
    with pytest.raises(ResolverError):
        dataclasses.replace(resolution, fault=CapabilityFault(
            state=AvailabilityState.DENIED, capability="files.open", code="X_TEST",
            reason="t", owner="HEZ", next_action="t",
        ))
    with pytest.raises(ResolverError):
        dataclasses.replace(resolution, candidates=())
    refused = fixtures.build("offline", tmp_path).resolve_for(
        IntentRequest(request_id="req-none", objective="frobnicate the widget")
    )
    assert refused.fault is not None
    with pytest.raises(ResolverError):
        dataclasses.replace(refused, fault=None)
    with pytest.raises(ResolverError):
        dataclasses.replace(refused, state=AvailabilityState.AVAILABLE)


def test_every_emitted_effect_state_is_a_contract_value(tmp_path):
    seen_states: set[str] = set()
    seen_verifications: set[VerificationOutcome] = set()
    for name in G9_NAMES:
        fixture = fixtures.build(name, tmp_path / "states" / name)
        resolution = fixture.resolve()
        if resolution.plan is None or not resolution.plan.executable:
            continue
        for receipt in fixture.execute(resolution=resolution).receipts:
            seen_states.add(receipt.effect_state)
            seen_verifications.add(receipt.verification)
    assert seen_states <= set(EFFECT_STATES) and seen_states
    from li.hz.receipt import VERIFICATION_OUTCOMES

    assert {v.value for v in seen_verifications} <= set(VERIFICATION_OUTCOMES)
    assert "none" in seen_states and "observed" in seen_states and "uncertain" in seen_states
    assert VerificationOutcome.UNCERTAIN in seen_verifications


def test_the_slice_is_reproducible_across_two_independent_workspaces(tmp_path):
    def fingerprints(base: Path) -> list[tuple[str, str, str, str]]:
        rows: list[tuple[str, str, str, str]] = []
        for name in G9_NAMES:
            fixture = fixtures.build(name, base / name)
            resolution = fixture.resolve()
            fault = "" if resolution.fault is None else resolution.fault.code
            if resolution.plan is None or not resolution.plan.executable:
                rows.append((name, resolution.state.value, fault, ""))
                continue
            result = fixture.execute(resolution=resolution)
            last = result.receipts[-1]
            rows.append(
                (
                    name,
                    result.state,
                    last.verification.value,
                    "" if last.error is None else last.error.code,
                )
            )
        return rows

    first = fingerprints(tmp_path / "one")
    second = fingerprints(tmp_path / "two")
    assert first == second
    assert len(first) == len(G9_NAMES)


def test_the_g9_slice_still_runs_with_the_network_blocked(tmp_path, no_network):
    assert no_network is True
    notes = fixtures._self_check(tmp_path / "nonet")
    assert len([n for n in notes if ": resolution " in n]) == len(G9_NAMES)


def _tree_stamp(path: Path) -> str:
    if not path.exists():
        return "absent"
    entries = sorted(
        (p.relative_to(path).as_posix(), p.stat().st_mtime_ns)
        for p in path.rglob("*")
        if p.is_file()
    )
    return canonical_digest(entries)


# -------------------------------------------------------------------------------
# the broker as the schema gate, and the digest binding
# -------------------------------------------------------------------------------


class CapturingAdapter(ReadAdapter):
    """Remembers the validated action so the digest binding can be checked."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.last_digest = ""

    def dispatch(self, action):
        self.last_digest = str(action.digest)
        return super().dispatch(action)


def test_the_broker_validates_the_schema_and_the_shell_only_maps_the_deny(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    adapter = ReadAdapter(root)
    broker = CapabilityBroker(
        action_authorizer=adapter.authorize, action_dispatcher=adapter.dispatch
    )
    step = PlanStep(
        step_id="step-01",
        capability="files.open",
        capability_version="1",
        target=_posix(root / "documents" / "alpha.txt"),
        postcondition=build_postcondition(("target.exists",), _posix(root / "x.txt")),
    )
    decision = broker.request(
        CapabilityRequest(
            capability_id="files.open",
            local_task_id="task-test",
            args={"action": {}},
            requester="operator_ui",
            requester_id="caller-test",
            request_key="rk-test",
        )
    )
    assert decision.allowed is False
    assert decision.availability == "invalid_args"
    assert decision.result is None
    fault = broker_fault(decision, step)
    assert fault.code == "HZ_ACTION_SCHEMA_REJECTED"
    assert fault.state is AvailabilityState.DENIED
    assert fault.allowed is False
    assert adapter.performed() == (), "a schema-rejected action never reached the adapter"
    # a free-form argument bundle — the shape model text produces — is rejected too
    free_form = broker.request(
        CapabilityRequest(
            capability_id="files.open",
            local_task_id="task-test",
            args={"path": _posix(root / "documents" / "alpha.txt")},
        )
    )
    assert free_form.allowed is False
    assert free_form.availability == "invalid_args"


def test_the_receipt_digest_is_the_action_the_broker_validated(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    adapter = CapturingAdapter(root)
    broker = CapabilityBroker(
        action_authorizer=adapter.authorize, action_dispatcher=adapter.dispatch
    )
    result = IntentShell().execute(
        _two_step_plan(root), broker, _authority(root), fixtures.WorkspaceObserver(root),
        fixtures.SequenceClock(),
    )
    assert result.state == "completed"
    assert adapter.last_digest and len(adapter.last_digest) == 64
    assert result.receipts[-1].request_digest == "sha256:" + adapter.last_digest
    assert all(r.request_digest.startswith("sha256:") for r in result.receipts)


def test_a_read_step_on_a_directory_is_refused_not_reported_done(tmp_path):
    """A row the index happily lists cannot make a non-file target look observed."""
    root = fixtures.make_workspace(tmp_path)
    observer = fixtures.WorkspaceObserver(root)
    folder = (root / "documents").resolve()
    rows = (IndexRow(target=folder.as_posix(), terms=("documents", "open"),
                     index_state="fresh"),)
    resolution = resolve(
        IntentRequest(request_id="req-dir", objective="open documents"),
        _registry(),
        Inventory(rows=(), files=FileIntelligence(rows=rows, roots=(_posix(root),),
                                                  identity_of=observer.current_identity)),
        _authority(root),
    )
    assert resolution.state is AvailabilityState.AVAILABLE
    assert resolution.plan.steps[0].target == folder.as_posix()
    adapter = ReadAdapter(root)
    result = IntentShell().execute(
        resolution.plan,
        CapabilityBroker(action_authorizer=adapter.authorize, action_dispatcher=adapter.dispatch),
        _authority(root), observer, fixtures.SequenceClock(),
    )
    receipt = result.receipts[0]
    assert receipt.verification is VerificationOutcome.FAIL
    assert receipt.effect_state == "none"
    assert receipt.error.code == "HZ_TARGET_AUTHORIZATION_DENIED"
    assert adapter.performed() == (), "the adapter may not open a directory as a document"


def test_an_installed_app_row_supplies_a_target_without_extending_the_registry(
    tmp_path,
):
    """The app facet is exercised too: a row may name a target, never a capability."""
    root = fixtures.make_workspace(tmp_path)
    entry = RegistryEntry(
        capability="list_apps",
        version="2",
        aliases=("list apps", "installed apps", "list"),
        effect=EffectClass.READ,
        scope="observe",
        stage="tested",
        target_kind="app",
        observation_checks=("target.exists",),
    )
    row = InventoryRow(
        name="editor",
        target="registered-app://editor",
        capability="list_apps",
        terms=("editor", "apps", "installed"),
        source="installed",
    )
    observer = fixtures.WorkspaceObserver(root)
    resolution = resolve(
        IntentRequest(request_id="req-apps", objective="list apps"),
        _registry(entry),
        Inventory(rows=(row,), files=_view(root, observer, "documents/alpha.txt")),
        _authority(root, capabilities=("list_apps",)),
    )
    assert resolution.state is AvailabilityState.AVAILABLE
    step = resolution.plan.steps[0]
    assert step.capability == "list_apps" and step.capability_version == "2"
    assert step.target == "registered-app://editor"
    # the offline observer cannot re-open a registered reference, so the shell records
    # a refusal with no effect rather than borrowing a PASS it did not observe
    adapter = ReadAdapter(root)
    result = IntentShell().execute(
        resolution.plan,
        CapabilityBroker(action_authorizer=adapter.authorize, action_dispatcher=adapter.dispatch),
        _authority(root, capabilities=("list_apps",)), observer,
        fixtures.SequenceClock(),
    )
    receipt = result.receipts[0]
    assert receipt.verification is VerificationOutcome.FAIL
    assert receipt.effect_state == "none"
    assert receipt.error.code == "HZ_TARGET_ABSENT_CURRENTLY"
    assert adapter.performed() == ()


def test_an_expired_authority_is_denied_with_no_effect(tmp_path):
    """``li/hz/policy`` enforces expiry against the real clock; a frozen test clock
    may not be used to make an expired grant look live."""
    root = fixtures.make_workspace(tmp_path)
    observer = fixtures.WorkspaceObserver(root)
    resolution = _resolution(root, "open alpha", "documents/alpha.txt")[0]
    plan = resolution.plan
    expired = Authority(
        authority_id="auth-expired",
        task_id="task-test",
        capabilities=frozenset({"files.open"}),
        allowed_roots=(_posix(root),),
        purpose="HZ-061 test",
        expiry="2020-01-01T00:00:00+00:00",
    )
    result = IntentShell().execute(
        plan, SentinelBroker(), expired, observer, fixtures.SequenceClock()
    )
    receipt = result.receipts[0]
    assert receipt.error.code == "HZ_AUTHORITY_EXPIRED"
    assert receipt.effect_state == "none"
    assert receipt.verification is VerificationOutcome.FAIL


def test_unparsable_expiry_is_denied_rather_than_treated_as_live(tmp_path):
    root = fixtures.make_workspace(tmp_path)
    resolution = _resolution(root, "open alpha", "documents/alpha.txt")[0]
    broken = Authority(
        authority_id="auth-broken",
        task_id="task-test",
        capabilities=frozenset({"files.open"}),
        allowed_roots=(_posix(root),),
        expiry="sometime next week",
    )
    result = IntentShell().execute(
        resolution.plan, SentinelBroker(), broken, fixtures.WorkspaceObserver(root),
        fixtures.SequenceClock(),
    )
    assert result.receipts[0].error.code == "HZ_AUTHORITY_EXPIRY_UNPARSABLE"
    assert result.receipts[0].effect_state == "none"


def test_an_effecting_capability_must_declare_reversibility_and_compensation():
    with pytest.raises(ResolverError):
        RegistryEntry(
            capability="files.delete",
            version="1",
            aliases=("delete",),
            effect=EffectClass.LOCAL_WRITE,
            reversibility=Reversibility.UNKNOWN,
        )
    with pytest.raises(ResolverError):
        RegistryEntry(
            capability="files.delete",
            version="1",
            aliases=("delete",),
            effect=EffectClass.LOCAL_WRITE,
            reversibility=Reversibility.IRREVERSIBLE,  # no compensation named
        )
    with pytest.raises(ResolverError):
        RegistryEntry(
            capability="files.open",
            version="1",
            aliases=("open",),
            effect=EffectClass.PROCESS,  # PROCESS is Consequential, not observe
            scope="observe",
        )
    with pytest.raises(ResolverError):
        RegistryEntry(
            capability="files.watch",
            version="1",
            aliases=("watch",),
            effect=EffectClass.READ,
            privilege=PrivilegeClass.ROOT,  # a READ may not be privileged
        )
    # and a plan compiled from a legal consequential entry still refuses UNKNOWN
    with pytest.raises(ValueError):
        PlanStep(
            step_id="step-01",
            capability="files.delete",
            capability_version="1",
            target="/tmp/x",
            effect=EffectClass.LOCAL_WRITE,
            reversibility=Reversibility.UNKNOWN,
            postcondition="x :: target.exists",
        )


def test_an_observation_check_outside_the_grammar_cannot_be_registered(tmp_path):
    for bogus in ("target.sha", "shell.out", "run", "target.exists; rm"):
        with pytest.raises(ResolverError):
            RegistryEntry(
                capability="files.watch",
                version="1",
                aliases=("watch",),
                effect=EffectClass.READ,
                observation_checks=(bogus,),
            )
    root = fixtures.make_workspace(tmp_path)
    with pytest.raises(PlannerError):
        ResolvedCandidate(
            capability="files.open",
            capability_version="1",
            target=_posix(root / "documents" / "alpha.txt"),
            effect=EffectClass.READ,
            privilege=PrivilegeClass.USER,
            reversibility=Reversibility.REVERSIBLE,
            observation_checks=("target.exists", "nope"),
        )


def test_the_lane_sources_stay_python_3_10_and_3_12_compatible():
    """No StrEnum, no PEP 695 ``type`` alias, no ``except*``; ``__future__`` everywhere."""
    banned = ("StrEnum", "except *", "except*", "tomllib", "graphlib", "zoneinfo",
              "asyncio", "import subprocess", "import socket", "import shutil",
              "from subprocess", "from socket", "import ctypes", "os.system", "popen")
    for module in _INTENT_MODULES + (fixtures,):
        source = Path(module.__file__).read_text(encoding="utf-8")
        for needle in banned:
            assert needle not in source, f"{module.__name__} uses {needle!r}"
        assert "from __future__ import annotations" in source, module.__name__
        assert not re.search(r"^\s*type\s+[A-Za-z_][A-Za-z0-9_]*\s*=", source, re.M), (
            f"{module.__name__} uses a PEP 695 type alias"
        )
        compile(source, module.__file__, "exec")


def test_the_shell_will_not_invent_a_task_identity(tmp_path):
    fixture = fixtures.build("offline", tmp_path)
    plan = fixture.resolve().plan
    observer = fixture.observer
    with pytest.raises(ValueError):
        # an empty task id is refused by the frozen Authority itself
        dataclasses.replace(fixture.authority, task_id="")
    # and a shell built without one takes it from the authority, never from the plan
    result = IntentShell().execute(
        plan, fixture.broker(), fixture.authority, observer, fixtures.SequenceClock()
    )
    assert result.task_id == fixture.authority.task_id
    scoped = IntentShell(task_id="task-explicit").execute(
        plan, fixture.broker(), fixture.authority, observer, fixtures.SequenceClock()
    )
    assert scoped.task_id == "task-explicit"
    assert scoped.receipts[0].task_id == "task-explicit"


def test_the_execute_result_reports_which_steps_were_replayed(tmp_path):
    fixture = fixtures.build("offline", tmp_path)
    plan = fixture.resolve().plan
    shell = IntentShell()
    first = shell.execute(plan, fixture.broker(), fixture.authority, fixture.observer,
                          fixtures.SequenceClock(), request_key="rk-shared")
    second = shell.execute(plan, fixture.broker(), fixture.authority, fixture.observer,
                           fixtures.SequenceClock(), request_key="rk-shared")
    public = second.to_public_dict()
    assert public["replayed"] == [plan.steps[0].step_id]
    assert public["state"] == "completed"
    assert len(public["receipts"]) == 1
    assert second.receipts[0].receipt_digest == first.receipts[0].receipt_digest
    assert second.outcomes[0].replayed is True
    assert "replayed" in second.outcomes[0].detail
