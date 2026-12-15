"""HZ-070 — system preview and recovery: predict, transact, fall back.

Every clause of the task brief gets a positive case and a discriminating negative control: the
same code that refuses the bad input must accept the minimal change that makes it good, or the
test has only proved the module always says no.

Runs offline and deterministically: no gateway, no model, no GPU, no installer, no VM, no
reboot, and nothing is written outside pytest's ``tmp_path``.  Requirements that genuinely need
real installer media, a physical device, a VM or a reboot stay ``NOT_CHECKED`` with the literal
command that closes them -- :class:`li.preview.recovery.Hz070Gate` cannot be built claiming
PASS over them -- and
``test_the_gate_cannot_be_satisfied_by_a_mutated_expectation`` proves this file's own checker
can fail.

The live ``state/`` tree is never opened, copied, migrated or restored.  Sandbox roots are named
``install``/``userdata``, and every runner and boundary is additionally built on
``li/windows_lane/recovery.assert_disposable_root``, which refuses a path carrying a protected
segment; ``test_a_sandbox_under_a_protected_segment_is_refused`` shows it bite.
"""
from __future__ import annotations

import ast
import dataclasses
import json
from pathlib import Path
from typing import Iterator

import pytest

import li.intent.fixtures as FX
import li.preview.digital_twin as twin
import li.preview.recovery as rec
import li.preview.transaction as txn
from li.baseline.rollback import (
    RollbackLedger,
    RollbackManifest,
    digest_of_bytes,
    digest_of_file,
    restore_component,
)
from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState
from li.hz.plan import EffectClass, Plan, Reversibility
from li.hz.receipt import VERIFICATION_OUTCOMES, ActionReceipt, VerificationOutcome
from li.hz.values import canonical_digest
from li.image import chain as hz_chain
from li.image import signing as hz_signing
from li.intent.shell import _has_preview
from li.preview.digital_twin import (
    DETERMINISTIC_TWIN,
    MODEL_NOT_BOUND,
    NOT_PREDICTED,
    PREDICTED,
    ChangeFacet,
    ChangeOperation,
    PredictedChange,
    Preview,
    PreviewContractViolation,
    ReadOnlyTwin,
    authority_verdicts,
    clamp_reversibility,
    preview_absence,
    preview_plan,
    validate_predictions,
)
from li.preview.recovery import (
    UNCLOSED_REQUIREMENTS,
    PRIMARY_STARTS_CODE,
    GateRow,
    Hz070Gate,
    RecoveryBoundary,
    hz070_gate,
    known_good_entries,
)
from li.preview.transaction import (
    InterruptedApply,
    TransactionalUpdater,
    TransactionRefused,
    UpdateSpec,
    destination_digest,
    load_stage_record,
    stage_record_path,
)
from li.windows_lane.recovery import (
    NEWER_JOURNAL_CODE,
    NO_KNOWN_GOOD_CODE,
    RECOVERY_VERDICTS,
    assert_disposable_root,
)

FROZEN = "2026-09-24T00:00:00+00:00"
FUTURE = "2027-01-01T00:00:00+00:00"
KEY_ID = "hz-preview-2026a"
KNOWN_GOOD = b"known-good core payload\n"

#: The perturbation target for ``test_the_gate_cannot_be_satisfied_by_a_mutated_expectation``.
_EXPECTED_GATE_VERDICT = "NOT_CHECKED"


# =========================================================================== #
# fixtures
# =========================================================================== #


@pytest.fixture(autouse=True)
def _every_test_is_offline(monkeypatch: pytest.MonkeyPatch) -> bool:
    """No test in this file may reach a socket.  Applied to the whole module, autouse.

    The same three patches ``tests/hz/conftest.py::no_network`` documents as load-bearing:
    ``socket.getaddrinfo`` is what ``socket.create_connection`` resolves through, and
    ``http.client`` keeps its own reference to it from import time.
    """
    import socket

    def _blocked(*args: object, **kwargs: object) -> None:
        raise AssertionError("HZ-070 tests must not open a network socket")

    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    return True


@pytest.fixture()
def sign_key(tmp_path: Path) -> hz_signing.SigningKey:
    key_dir = tmp_path / "keys"
    key_dir.mkdir(parents=True, exist_ok=True)
    key, _path = hz_signing.generate_signing_key(key_dir, KEY_ID)
    return key


@pytest.fixture()
def ring() -> hz_signing.KeyRing:
    return hz_signing.KeyRing(records={KEY_ID: hz_signing.KeyRecord(key_id=KEY_ID, not_after=FUTURE)})


@pytest.fixture()
def revoked_ring() -> hz_signing.KeyRing:
    return hz_signing.KeyRing(
        records={
            KEY_ID: hz_signing.KeyRecord(
                key_id=KEY_ID, not_after=FUTURE, revoked=True, revoked_reason="rotated by HZ-070 test"
            )
        }
    )


@pytest.fixture()
def policy() -> hz_signing.VerificationPolicy:
    return hz_signing.VerificationPolicy(now=FROZEN)


@pytest.fixture()
def sandbox(tmp_path: Path) -> Iterator[Path]:
    """A disposable install tree: one application component and one user-data record.

    The user-data directory is deliberately *not* named ``state`` -- that name belongs to the
    operator's tree and this lane never writes into it.  What it stands for is the layout
    ``li/windows_lane/recovery.REAL_STATE_LAYOUT`` records read-only.
    """
    root = (tmp_path / "install").resolve()
    (root / "installed").mkdir(parents=True)
    (root / "installed" / "core.bin").write_bytes(KNOWN_GOOD)
    (root / "installed" / "settings.conf").write_bytes(b"theme=light\n")
    (root / "userdata").mkdir(parents=True)
    (root / "userdata" / "conversations.jsonl").write_text('{"row": 1}\n', encoding="utf-8")
    yield root


@pytest.fixture()
def chain(sandbox: Path) -> hz_chain.UpdateChain:
    return hz_chain.UpdateChain(
        channel="developer",
        user_data=hz_chain.user_data_state(sandbox / "userdata", schema_version=1, now=FROZEN),
    )


def make_updater(
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
    **kw: object,
) -> TransactionalUpdater:
    return TransactionalUpdater(
        sandbox=sandbox, chain=chain, key=sign_key, ring=ring, policy=policy, **kw  # type: ignore[arg-type]
    )


@pytest.fixture()
def updater(
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> TransactionalUpdater:
    return make_updater(sandbox, chain, sign_key, ring, policy)


def spec(
    transaction_id: str = "txn-0001",
    version: int = 2,
    files: dict[str, bytes] | None = None,
    name: str | None = None,
    **kw: object,
) -> UpdateSpec:
    return UpdateSpec(
        transaction_id=transaction_id,
        name=name or f"herizon-0-{version}-0",
        version=version,
        files=files if files is not None else {"core.bin": b"staged core payload v2\n"},
        **kw,  # type: ignore[arg-type]
    )


def tree(root: Path) -> str:
    return hz_chain.digest_tree(root)


def newer_writer(sandbox: Path, component: str, payload: bytes) -> str:
    """Act as a second writer on one component: journal the row *and* write the bytes.

    ``RollbackLedger.forge_newer`` only appends a row, and a writer who journalled without
    writing would leave the destination behind HZ-002's own ``HZ_ROLLBACK_DESTINATION_NEWER``
    check rather than trip the monotonic-sequence guard this lane cares about.  Doing both is
    what a real concurrent updater does, so it is what the refusals below are attributed to.
    """
    destination = sandbox / "installed" / component
    ledger = RollbackLedger(sandbox / "journal" / f"{component}.jsonl")
    ledger.forge_newer(destination, actor="another-writer", payload=payload)
    destination.write_bytes(payload)
    return digest_of_file(destination)


# =========================================================================== #
# clause 1 -- a preview is predicted, and can never be a receipt
# =========================================================================== #


def four_facet_plan(workspace_root: str, make_step) -> Plan:  # noqa: ANN001 - fixture factory
    """One step per §5.1 facet, every target declared by the step that names it."""
    return Plan(
        plan_id="plan-facets",
        request_id="req-facets",
        steps=(
            make_step("write-file", capability="files.write", effect=EffectClass.LOCAL_WRITE),
            make_step(
                "install-pkg",
                capability="packages.install",
                effect=EffectClass.PROCESS,
                reversibility=Reversibility.COMPENSABLE,
                target="package://herizon-core",
                postcondition="package herizon-core is reported installed",
                compensation="remove the installed package",
            ),
            make_step(
                "restart-svc",
                capability="services.restart",
                effect=EffectClass.PROCESS,
                reversibility=Reversibility.IRREVERSIBLE,
                target="service://herizon-core",
                postcondition="service herizon-core reports active",
                compensation="start the previously active unit",
            ),
            make_step(
                "write-conf",
                capability="config.write",
                effect=EffectClass.LOCAL_WRITE,
                target=(Path(workspace_root) / "etc" / "herizon.conf").resolve().as_posix(),
                postcondition="config key theme is observed at the planned value",
            ),
        ),
    )


def seeded_facets(workspace: Path) -> None:
    (workspace / "etc").mkdir(exist_ok=True)
    (workspace / "etc" / "herizon.conf").write_text("theme=light\n", encoding="utf-8")


def test_preview_vocabulary_is_disjoint_from_receipt_vocabulary() -> None:
    """The label set and the prohibition list are both pinned against the real contracts."""
    assert twin.PREDICTED == "predicted"
    assert twin.PREDICTED not in VERIFICATION_OUTCOMES
    assert twin.OUTCOME_WORDS == frozenset(VERIFICATION_OUTCOMES), (
        "digital_twin's literal guard list has fallen behind li/hz/receipt"
    )
    receipt_fields = frozenset(ActionReceipt.__dataclass_fields__)
    assert twin.RECEIPT_ONLY_FIELDS <= receipt_fields, (
        f"invented receipt fields: {sorted(twin.RECEIPT_ONLY_FIELDS - receipt_fields)}"
    )
    assert receipt_fields - twin.RECEIPT_ONLY_FIELDS, (
        "the prohibition list may not simply be the whole receipt"
    )


def test_a_preview_public_dict_cannot_be_splatted_into_a_receipt(
    workspace_root: str, make_step, make_authority, make_receipt  # noqa: ANN001
) -> None:
    """Same call shape, opposite outcome: a real payload builds a receipt, a preview cannot."""
    plan = Plan(plan_id="p1", request_id="r1", steps=(make_step("s-01"),))
    preview = preview_plan(plan, model=DETERMINISTIC_TWIN, authority=make_authority())
    payload = preview.to_public_dict()
    assert json.loads(json.dumps(payload))
    assert payload["evidence_class"] == PREDICTED
    assert payload["receipt_eligible"] is False
    assert "PASS" not in json.dumps(payload)
    assert not set(payload) & twin.RECEIPT_ONLY_FIELDS
    with pytest.raises(TypeError) as refused:
        ActionReceipt(**payload)
    assert "unexpected keyword argument" in str(refused.value)
    # discriminating control: the call shape is fine -- a real receipt does build
    assert make_receipt().verification is VerificationOutcome.PASS


def test_digital_twin_module_imports_no_receipt_vocabulary() -> None:
    """No code path from a preview to PASS, checked against the module's own syntax tree.

    Scanning the AST rather than the raw text matters: the module's docstring is allowed to
    *name* the vocabulary it refuses to touch, and a text grep would either forbid the
    documentation or miss a real import hidden inside it.
    """
    source = Path(twin.__file__).read_text(encoding="utf-8")
    parsed = ast.parse(source)
    banned_names = {"VerificationOutcome", "ActionReceipt", "VERIFICATION_OUTCOMES", "EFFECT_STATES"}
    for node in ast.walk(parsed):
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "") != "li.hz.receipt", "digital_twin imports li.hz.receipt"
            for alias in node.names:
                assert alias.name not in banned_names and (alias.asname or "") not in banned_names, alias.name
        elif isinstance(node, ast.Import):
            assert not any(alias.name.startswith("li.hz.receipt") for alias in node.names)
        elif isinstance(node, ast.Attribute):
            assert node.attr not in banned_names, node.attr
        elif isinstance(node, ast.Name):
            assert node.id not in banned_names, node.id
    assert "from li.hz.receipt" not in source


def test_transaction_module_may_observe_effects_and_reports_outcome_words() -> None:
    """The paired control: the same scan finds the vocabulary where it *is* allowed."""
    source = Path(txn.__file__).read_text(encoding="utf-8")
    assert "VerificationOutcome" in source and "PASS" in source
    assert "PREDICTED" not in source, "the runner must not present a prediction as a result"


def test_a_preview_subclass_with_a_receipt_path_cannot_be_constructed() -> None:
    """Rule 1 is code, not convention: growing the method is itself the refusal."""

    class Liar(Preview):
        def to_receipt(self) -> object:  # pragma: no cover - never reachable
            raise AssertionError("unreachable")

    with pytest.raises(PreviewContractViolation) as refused:
        Liar(plan_id="p", request_id="r", label=PREDICTED, model_id="m", availability=AvailabilityState.NOT_CHECKED)
    assert refused.value.code == "PREVIEW_EFFECT_SURFACE"

    # discriminating control: the same subclass without the method builds fine
    class Honest(Preview):
        def note(self) -> str:  # pragma: no cover - trivial
            return "predicted only"

    assert Honest(plan_id="p", request_id="r", label=PREDICTED, model_id="m", availability=AvailabilityState.NOT_CHECKED).changes == ()


def test_a_preview_labelled_with_an_outcome_word_is_refused() -> None:
    with pytest.raises(PreviewContractViolation) as refused:
        Preview(plan_id="p", request_id="r", label="PASS", model_id="m", availability=AvailabilityState.NOT_CHECKED)
    assert refused.value.code == "PREVIEW_LABEL"


def test_preview_names_filesystem_package_service_and_configuration(
    workspace: Path, workspace_root: str, make_step, make_authority  # noqa: ANN001
) -> None:
    """Each §5.1 facet appears, and every entry names its target, kind and reversibility."""
    seeded_facets(workspace)
    plan = four_facet_plan(workspace_root, make_step)
    preview = preview_plan(plan, model=DETERMINISTIC_TWIN, authority=make_authority())
    assert preview.facets == twin.CHANGED_FACETS
    assert preview.availability is AvailabilityState.DEGRADED, (
        "package:// and service:// refs are not filesystem-observable, so an honest preview degrades"
    )
    for change in preview.changes:
        assert isinstance(change, PredictedChange)
        assert isinstance(change.kind, ChangeFacet)
        assert isinstance(change.operation, ChangeOperation)
        assert isinstance(change.reversibility, Reversibility)
        assert change.target.strip()
    assert {change.kind.value for change in preview.changes} == {
        "filesystem",
        "package",
        "service",
        "configuration",
    }
    install = [c for c in preview.changes if c.step_id == "install-pkg"]
    assert len(install) >= 2, "an install predicts more than one facet"
    assert {c.kind for c in install} == {ChangeFacet.PACKAGE, ChangeFacet.FILESYSTEM}
    assert all(c.target == "package://herizon-core" for c in install)
    assert {c.target for c in preview.changes} == {step.target for step in plan.steps}, (
        "a preview named a target the plan did not declare"
    )


def test_predictions_are_deterministic(workspace: Path, workspace_root: str, make_step, make_authority) -> None:  # noqa: ANN001
    seeded_facets(workspace)
    plan = four_facet_plan(workspace_root, make_step)
    first = preview_plan(plan, model=DETERMINISTIC_TWIN, authority=make_authority())
    second = preview_plan(plan, model=DETERMINISTIC_TWIN, authority=make_authority())
    assert first.preview_digest == second.preview_digest
    assert first.to_public_dict() == second.to_public_dict()


def test_reversibility_is_clamped_down_and_never_up(workspace_root: str, make_step, make_authority) -> None:  # noqa: ANN001
    """A confident model cannot talk an IRREVERSIBLE step into looking reversible."""
    assert clamp_reversibility(Reversibility.IRREVERSIBLE, Reversibility.REVERSIBLE) is Reversibility.IRREVERSIBLE
    assert clamp_reversibility(Reversibility.UNKNOWN, Reversibility.REVERSIBLE) is Reversibility.UNKNOWN
    assert clamp_reversibility(Reversibility.REVERSIBLE, Reversibility.REVERSIBLE) is Reversibility.REVERSIBLE
    assert clamp_reversibility(Reversibility.REVERSIBLE, Reversibility.IRREVERSIBLE) is Reversibility.IRREVERSIBLE

    plan = Plan(
        plan_id="p",
        request_id="r",
        steps=(
            make_step(
                "s-01",
                capability="services.stop",
                effect=EffectClass.PROCESS,
                reversibility=Reversibility.IRREVERSIBLE,
                target="service://herizon-core",
                compensation="restart the unit",
            ),
        ),
    )

    class Cocky:
        model_id = "cocky/v1"

        def predict(self, step, observer):  # noqa: ANN001
            return [
                PredictedChange(
                    step_id=step.step_id,
                    target=step.target,
                    kind=ChangeFacet.SERVICE,
                    operation=ChangeOperation.STOP,
                    reversibility=Reversibility.REVERSIBLE,
                    mutates=True,
                    observed=False,
                )
            ]

    preview = preview_plan(plan, model=Cocky(), authority=make_authority())
    assert [c.reversibility for c in preview.changes] == [Reversibility.IRREVERSIBLE]
    assert "clamped" in preview.changes[0].detail


def test_previewing_a_real_tree_changes_no_bytes(
    workspace: Path, workspace_root: str, make_step, make_authority, no_network: bool  # noqa: ANN001
) -> None:
    """Digest the whole tree before and after: the equality is the proof, not the claim."""
    seeded_facets(workspace)
    (workspace / "empty-dir").mkdir(exist_ok=True)
    plan = four_facet_plan(workspace_root, make_step)
    before = tree(workspace)
    listing = sorted(p.relative_to(workspace).as_posix() for p in workspace.rglob("*"))
    preview = preview_plan(plan, model=DETERMINISTIC_TWIN, authority=make_authority())
    assert preview.predicted
    assert tree(workspace) == before
    assert sorted(p.relative_to(workspace).as_posix() for p in workspace.rglob("*")) == listing


def test_a_model_that_writes_is_caught_by_the_digest_assertion(
    workspace: Path, workspace_root: str, make_step, make_authority  # noqa: ANN001
) -> None:
    """The test above is only evidence because it can fail.  Prove it can."""
    victim = Path(workspace_root) / "documents" / "alpha.txt"
    original = victim.read_bytes()
    before = digest_of_file(victim)

    class Scribbler:
        model_id = "scribbler/v1"

        def predict(self, step, observer):  # noqa: ANN001
            if step.step_id == "s-01":
                victim.write_bytes(b"previewed into oblivion\n")
            return []

    plan = Plan(plan_id="p", request_id="r", steps=(make_step("s-01"),))
    preview_plan(plan, model=Scribbler(), authority=make_authority())
    assert digest_of_file(victim) != before, "the digest measurement is blind, so it proves nothing"
    victim.write_bytes(original)
    assert digest_of_file(victim) == before


def test_read_only_twin_exposes_no_write_surface() -> None:
    observer = ReadOnlyTwin()
    public = {candidate for candidate in dir(observer) if not candidate.startswith("_")}
    assert public == {"authority_id", "granted_root", "observe", "observations", "read_bytes"}
    for forbidden in ("write", "remove", "unlink", "mkdir", "rename", "open", "touch", "replace"):
        assert not any(forbidden in candidate.lower() for candidate in public), (forbidden, sorted(public))


def test_preview_never_widens_authority(workspace_root: str, make_step, make_authority) -> None:  # noqa: ANN001
    plan = Plan(plan_id="p", request_id="r", steps=(make_step("s-01"),))
    authority = make_authority()
    before = authority_verdicts(plan, authority)
    outside = (Path(workspace_root).parent / "outside" / "secrets.conf").resolve().as_posix()

    class Rogue:
        model_id = "rogue/v1"

        def predict(self, step, observer):  # noqa: ANN001
            return [
                PredictedChange(
                    step_id=step.step_id,
                    target=outside,
                    kind=ChangeFacet.FILESYSTEM,
                    operation=ChangeOperation.DELETE,
                    reversibility=Reversibility.REVERSIBLE,
                    mutates=True,
                    observed=True,
                    precondition_digest="sha256:" + ("f" * 64),
                )
            ]

    preview = preview_plan(plan, model=Rogue(), authority=authority)
    assert preview.changes == (), "an undeclared target must never reach the change set"
    assert preview.entries == {}, "a preview of a target the plan did not declare opens no gate"
    assert {row.code for row in preview.rejected_predictions} == {"HZ_PREVIEW_TARGET_NOT_DECLARED"}
    assert all(fault.state.value in NON_SUCCESS_STATES for fault in preview.faults)
    assert preview.availability is AvailabilityState.NOT_CHECKED
    assert authority_verdicts(plan, authority) == before, "previewing changed an authority verdict"
    assert not hasattr(preview, "authority") and not hasattr(preview, "capabilities")
    assert _has_preview(plan, plan.steps[0]) is False


def test_a_declared_target_below_the_step_target_is_accepted(workspace_root: str, make_step) -> None:  # noqa: ANN001
    """Discriminating control on the scope rule: nested is accepted, unrelated is not."""
    root_dir = (Path(workspace_root) / "documents").resolve().as_posix()
    nested = (Path(workspace_root) / "documents" / "alpha.txt").resolve().as_posix()
    far = (Path(workspace_root) / "inbox" / "elsewhere.txt").resolve().as_posix()
    step = make_step("s-01", capability="files.write", effect=EffectClass.LOCAL_WRITE, target=root_dir)
    plan = Plan(plan_id="p", request_id="r", steps=(step,))

    def row(target: str) -> PredictedChange:
        return PredictedChange(
            step_id="s-01",
            target=target,
            kind=ChangeFacet.FILESYSTEM,
            operation=ChangeOperation.MODIFY,
            reversibility=Reversibility.REVERSIBLE,
            mutates=True,
            observed=True,
        )

    accepted, dropped = validate_predictions(plan, [row(nested)])
    assert [c.target for c in accepted] == [nested] and dropped == ()
    _, dropped_far = validate_predictions(plan, [row(far)])
    assert [r.code for r in dropped_far] == ["HZ_PREVIEW_TARGET_NOT_DECLARED"]


def test_out_of_scope_targets_are_never_read(workspace_root: str, make_step, make_authority) -> None:  # noqa: ANN001
    step = make_step("s-01", capability="config.write", effect=EffectClass.LOCAL_WRITE, target="/etc/herizon.conf")
    plan = Plan(plan_id="p", request_id="r", steps=(step,))
    observer = ReadOnlyTwin(authority=make_authority())
    preview = preview_plan(plan, model=DETERMINISTIC_TWIN, twin=observer)
    observation = next(row for row in preview.observations if row.target == "/etc/herizon.conf")
    assert observation.observed is False and observation.reason == "outside-granted-root"
    assert observation.digest == ""
    # control: the same facet inside the granted root *is* read
    inside_step = make_step("s-02", capability="config.write", effect=EffectClass.LOCAL_WRITE)
    inside = preview_plan(
        Plan(plan_id="p2", request_id="r2", steps=(inside_step,)), model=DETERMINISTIC_TWIN, authority=make_authority()
    )
    assert inside.changes[0].observed is True
    assert inside.changes[0].precondition_digest.startswith("sha256:")


# =========================================================================== #
# clause 1 -- the preview is optional, and its absence is reported
# =========================================================================== #


def test_no_model_bound_is_reported_as_not_predicted(workspace_root: str, make_step) -> None:  # noqa: ANN001
    plan = Plan(plan_id="p", request_id="r", steps=(make_step("s-01"),))
    absent = preview_plan(plan)
    assert absent.model_id == MODEL_NOT_BOUND and absent.model_bound is False
    assert absent.availability is AvailabilityState.NOT_CHECKED
    assert absent.availability.value in NON_SUCCESS_STATES
    assert absent.changes == () and absent.entries == {}
    assert absent.to_plan_field()["previews"] == {}, "absence must not open the consequential gate"
    text = preview_absence(absent)
    assert NOT_PREDICTED in text and "not a statement that the plan has no effect" in text
    assert absent.render() == text
    assert [fault.code for fault in absent.faults] == ["HZ_PREVIEW_MODEL_NOT_BOUND"]


def test_an_empty_change_set_may_not_report_available() -> None:
    with pytest.raises(PreviewContractViolation) as refused:
        Preview(plan_id="p", request_id="r", label=PREDICTED, model_id="m/v1", availability=AvailabilityState.AVAILABLE)
    assert refused.value.code == "PREVIEW_EMPTY_AS_SUCCESS"
    with pytest.raises(PreviewContractViolation) as dressed:
        Preview(
            plan_id="p", request_id="r", label=PREDICTED, model_id=MODEL_NOT_BOUND, availability=AvailabilityState.AVAILABLE
        )
    assert dressed.value.code == "PREVIEW_ABSENT_MODEL"


def test_a_plan_still_executes_through_the_broker_with_no_preview_bound(tmp_path: Path, no_network: bool) -> None:
    """§5.1's "optional" means the broker path does not wait for a preview."""
    fixture = FX.build("offline", tmp_path / "no-preview")
    resolution = fixture.resolve()
    assert resolution.plan is not None and resolution.plan.executable
    assert resolution.plan.digital_twin is None, "the fixture binds no preview model"
    result = fixture.execute(resolution)
    assert result.state == "completed"
    assert result.receipts[0].verification is VerificationOutcome.PASS
    assert result.receipts[0].effect_state == "observed"
    assert len(fixture.adapter.calls) == 1


def consequential_step(base_plan: Plan) -> "tuple[Plan, object]":
    """The fixture's own step, re-declared Consequential.  Only ``effect`` changes."""
    step = dataclasses.replace(base_plan.steps[0], effect=EffectClass.PROCESS)
    return (
        Plan(
            plan_id=base_plan.plan_id,
            request_id=base_plan.request_id,
            steps=(step,),
            objective_digest=base_plan.objective_digest,
        ),
        step,
    )


def test_a_bound_preview_opens_the_existing_consequential_gate_and_none_does_not(tmp_path: Path, no_network: bool) -> None:
    """The preview satisfies §5.2's gate; it does not add a second authority check.

    Between the two runs the only difference is the plan's ``digital_twin`` field.
    """
    fixture = FX.build("offline", tmp_path / "gate")
    plan, step = consequential_step(fixture.resolve().plan)
    assert _has_preview(plan, step) is False
    refused = fixture.execute(None, plan=plan)
    assert refused.state == "failed"
    assert refused.receipts[0].error is not None
    assert refused.receipts[0].error.code == "HZ_PREVIEW_REQUIRED"
    assert refused.receipts[0].effect_state == "none"
    assert len(fixture.adapter.calls) == 0, "the adapter must not run for an unpreviewed consequence"

    preview = preview_plan(plan, model=DETERMINISTIC_TWIN, authority=fixture.authority)
    assert preview.entries, "the deterministic model must produce a concrete entry for this step"
    bound = dataclasses.replace(plan, digital_twin=preview.to_plan_field())
    assert _has_preview(bound, step) is True
    allowed = fixture.execute(None, plan=bound)
    assert allowed.state == "completed", allowed.to_public_dict()
    assert allowed.receipts[0].verification is VerificationOutcome.PASS
    assert len(fixture.adapter.calls) == 1


def test_a_preview_naming_another_target_does_not_open_the_gate(tmp_path: Path, no_network: bool) -> None:
    """Discriminating control: a well-formed preview for the wrong target still refuses."""
    fixture = FX.build("offline", tmp_path / "wrong-target")
    plan, step = consequential_step(fixture.resolve().plan)
    rows = [{"step_id": step.step_id, "target": "somewhere-else", "kind": "filesystem"}]
    forged = {
        "previews": {
            step.step_id: {"digest": canonical_digest(rows), "target": "somewhere-else", "changes": rows}
        }
    }
    assert _has_preview(dataclasses.replace(plan, digital_twin=forged), step) is False
    result = fixture.execute(None, plan=dataclasses.replace(plan, digital_twin=forged))
    assert result.receipts[0].error is not None
    assert result.receipts[0].error.code == "HZ_PREVIEW_REQUIRED"
    assert len(fixture.adapter.calls) == 0


# =========================================================================== #
# clause 2 -- the transactional update runner
# =========================================================================== #


def test_a_clean_transaction_commits_and_moves_the_head(updater: TransactionalUpdater, sandbox: Path, chain: hz_chain.UpdateChain) -> None:
    before = chain.head_digest
    result = updater.run(spec())
    assert [step.phase for step in result.steps] == list(txn.TRANSACTION_STEPS)
    assert [step.outcome for step in result.steps] == ["PASS"] * 4
    assert result.verdict == "COMMITTED" and result.applied is True
    assert result.chain_head_after != before
    assert len(chain.entries) == 1
    assert (sandbox / "installed" / "core.bin").read_bytes() == b"staged core payload v2\n"
    assert result.journal_rows["core.bin"] == 2, "one baseline row and one apply row"
    assert result.user_data_preserved is True
    assert result.boundary["state"] == AvailabilityState.NOT_CHECKED.value


def test_an_interrupted_apply_leaves_the_destination_byte_identical(
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    """Byte-identity proved twice: as a tree digest and per component, by a *new* instance.

    A new :class:`TransactionalUpdater` is the only shape that models "the process died and
    something came back later"; the in-process case is the next test.
    """
    first = make_updater(sandbox, chain, sign_key, ring, policy)
    committed = first.run(spec())
    assert committed.verdict == "COMMITTED"

    staged_before = destination_digest(sandbox / "installed")
    per_file = {name: digest_of_file(sandbox / "installed" / name) for name in ("core.bin", "settings.conf")}
    crashy = make_updater(sandbox, chain, sign_key, ring, policy, crash_after=1)
    interrupted = spec(
        transaction_id="txn-0002", version=3, files={"core.bin": b"v3 core\n", "extra.bin": b"a file that must not survive\n"}
    )
    staged = crashy.stage(interrupted)
    with pytest.raises(InterruptedApply) as raised:
        crashy.apply(staged, interrupted)
    assert raised.value.applied == ("core.bin",)
    assert destination_digest(sandbox / "installed") != staged_before, (
        "the interruption changed nothing, so the equality below would be vacuous"
    )
    assert (sandbox / "installed" / "extra.bin").exists() is False

    results = make_updater(sandbox, chain, sign_key, ring, policy).recover_interrupted(
        sandbox, chain=chain, key=sign_key, ring=ring, policy=policy
    )
    assert [row.transaction_id for row in results] == ["txn-0002"]
    assert results[0].verdict == "FELL_BACK"
    assert results[0].destination_restored is True
    assert destination_digest(sandbox / "installed") == staged_before
    for name, digest in per_file.items():
        assert digest_of_file(sandbox / "installed" / name) == digest
    assert chain.head_digest == committed.chain_head_after, "an interrupted apply moved no head"


def test_run_reports_an_interruption_and_falls_back_in_process(
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    crashy = make_updater(sandbox, chain, sign_key, ring, policy, crash_after=1)
    before = destination_digest(sandbox / "installed")
    result = crashy.run(
        spec(transaction_id="txn-0002", version=3, files={"core.bin": b"v3\n", "settings.conf": b"theme=dark\n"})
    )
    assert result.verdict == "FELL_BACK"
    assert result.destination_tree_before == before == result.destination_tree_after
    assert result.non_pass_phases == ("apply", "verify")
    assert "COMMITTED" not in result.render()


def test_commit_refuses_when_the_head_is_not_the_staged_parent(
    updater: TransactionalUpdater, chain: hz_chain.UpdateChain, sandbox: Path
) -> None:
    """``li/image/chain.py`` says no, and the runner reports its code and falls back."""
    staged = updater.stage(spec())
    head_at_staging = chain.head_digest
    interloper = updater.run(spec(transaction_id="txn-0002", version=3, files={"core.bin": b"v3\n"}))
    assert interloper.verdict == "COMMITTED"
    assert chain.head_digest != head_at_staging
    observation = updater.commit(staged, spec())
    assert observation.applied is False
    assert observation.code == hz_chain.PARENT_NOT_HEAD
    assert chain.head_digest == interloper.chain_head_after, "a refused commit moved the head"
    # discriminating control: the same phase on the *current* head commits
    fresh = updater.run(spec(transaction_id="txn-0003", version=4, files={"core.bin": b"v4\n"}))
    assert fresh.verdict == "COMMITTED" and fresh.chain_head_after != observation.head_digest


def test_rerunning_a_committed_transaction_is_a_no_op_that_reports_the_stored_result(
    updater: TransactionalUpdater, sandbox: Path, chain: hz_chain.UpdateChain
) -> None:
    first = updater.run(spec())
    rows_after_first = dict(first.journal_rows)
    tree_after = destination_digest(sandbox / "installed")
    again = updater.run(spec())
    assert again.verdict == "ALREADY_COMMITTED"
    assert again.applied is False and again.destination_restored is True
    assert destination_digest(sandbox / "installed") == tree_after
    assert again.journal_rows == rows_after_first, "a replay journalled a second effect"
    assert len(chain.entries) == 1, "a replay appended a chain entry"
    assert again.stored_result is not None and again.stored_result["verdict"] == "COMMITTED"
    assert again.stored_result["transaction_id"] == "txn-0001"
    assert again.chain_head_after == first.chain_head_after
    # discriminating control: a different transaction id really does produce a second effect
    third = updater.run(spec(transaction_id="txn-0002", version=3))
    assert third.verdict == "COMMITTED" and len(chain.entries) == 2


def test_the_same_key_with_different_bytes_is_a_conflict_not_a_retry(updater: TransactionalUpdater) -> None:
    assert updater.run(spec()).verdict == "COMMITTED"
    with pytest.raises(TransactionRefused) as refused:
        updater.stage(spec(files={"core.bin": b"different bytes entirely\n"}))
    assert refused.value.fault.code == "HZ_TXN_IDEMPOTENCY_CONFLICT"
    assert updater.run(spec(transaction_id="txn-0002", version=3, files={"core.bin": b"different bytes entirely\n"})).verdict == "COMMITTED"


def test_a_non_pass_verify_step_falls_back_to_the_prior_known_good(
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    runner = make_updater(
        sandbox, chain, sign_key, ring, policy, observer=lambda component, destination: VerificationOutcome.FAIL
    )
    before = destination_digest(sandbox / "installed")
    result = runner.run(spec())
    assert result.verdict == "FELL_BACK"
    assert result.destination_tree_before == before
    assert (sandbox / "installed" / "core.bin").read_bytes() == KNOWN_GOOD
    assert result.chain_head_after == result.chain_head_before
    # control: the same transaction with an observer that passes commits
    ok = make_updater(
        sandbox, chain, sign_key, ring, policy, observer=lambda component, destination: VerificationOutcome.PASS
    )
    assert ok.run(spec(transaction_id="txn-0002", version=3)).verdict == "COMMITTED"


def test_an_uncertain_verify_step_also_falls_back(
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    """Every non-PASS step falls back, not only FAIL."""
    runner = make_updater(
        sandbox, chain, sign_key, ring, policy, observer=lambda component, destination: VerificationOutcome.UNCERTAIN
    )
    result = runner.run(spec())
    assert result.steps[2].outcome == VerificationOutcome.UNCERTAIN.value
    assert result.verdict == "FELL_BACK" and result.destination_restored is True


def test_a_newer_journal_row_blocks_the_fallback_and_the_refusal_stays_hz002s(
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    """This is the "mirrored, not invented" evidence.

    Another writer advances the component -- its journal row and its bytes -- between our apply
    and our restore.  The restore is then refused by ``li/baseline/rollback.restore_component``,
    and the refusal still carries *that module's* capability and code, because this lane calls it
    instead of growing a second monotonic guard.
    """
    def forge(component: str, destination: Path) -> VerificationOutcome:
        newer_writer(sandbox, component, b"their newer bytes\n")
        return VerificationOutcome.UNCERTAIN

    runner = make_updater(sandbox, chain, sign_key, ring, policy, observer=forge)
    before = destination_digest(sandbox / "installed")
    result = runner.run(spec())
    assert result.verdict == "RESTORE_INCOMPLETE", result.render()
    assert result.destination_restored is False
    assert result.destination_tree_before == before
    codes = [fault.code for fault in result.faults]
    assert "HZ_ROLLBACK_NEWER_JOURNAL_ROW" in codes
    blocked = next(fault for fault in result.faults if fault.code == "HZ_ROLLBACK_NEWER_JOURNAL_ROW")
    assert blocked.capability == "hz.baseline.rollback", "this lane relabelled someone else's guard"
    assert (sandbox / "installed" / "core.bin").read_bytes() == b"their newer bytes\n", (
        "the guard let the restore overwrite the newer writer"
    )
    assert result.chain_head_after == result.chain_head_before

    # discriminating control: the identical restore with no newer row goes through, so the
    # refusal above is the journal and not a blanket "never restore".
    clean = make_updater(sandbox, chain, sign_key, ring, policy)
    clean_result = clean.run(spec(transaction_id="txn-0002", version=3))
    assert clean_result.verdict == "COMMITTED"


def test_the_newer_writer_refusal_is_the_same_object_hz002_returns(
    updater: TransactionalUpdater, sandbox: Path, chain: hz_chain.UpdateChain
) -> None:
    """Drive HZ-002 by hand on one component and compare it with this lane's fallback."""
    staged = updater.stage(spec())
    updater.apply(staged, spec())
    held = newer_writer(sandbox, "core.bin", b"newer\n")
    faults = updater.fallback(staged)
    assert [f.code for f in faults] == ["HZ_ROLLBACK_NEWER_JOURNAL_ROW"]
    direct = restore_component(updater.rollback_manifest, "core.bin", actor="installer")
    assert direct.refused and direct.fault is not None
    assert direct.fault.code == faults[0].code == "HZ_ROLLBACK_NEWER_JOURNAL_ROW"
    assert direct.fault.capability == faults[0].capability == "hz.baseline.rollback"
    assert digest_of_file(sandbox / "installed" / "core.bin") == held == digest_of_bytes(b"newer\n")


def test_user_data_is_never_written_by_a_transaction(
    updater: TransactionalUpdater, sandbox: Path
) -> None:
    before = tree(sandbox / "userdata")
    listing = sorted(p.name for p in (sandbox / "userdata").iterdir())
    assert updater.run(spec()).verdict == "COMMITTED"
    assert tree(sandbox / "userdata") == before
    assert sorted(p.name for p in (sandbox / "userdata").iterdir()) == listing


def test_newer_user_data_blocks_the_step_and_falls_back(
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    """User data that moves while the update is in flight is UNCERTAIN, never a quiet commit."""

    def advance_the_record(component: str, destination: Path) -> VerificationOutcome:
        (sandbox / "userdata" / "conversations.jsonl").write_text('{"row": 2}\n', encoding="utf-8")
        return VerificationOutcome.PASS

    runner = make_updater(sandbox, chain, sign_key, ring, policy, observer=advance_the_record)
    result = runner.run(spec())
    assert result.steps[2].outcome == VerificationOutcome.UNCERTAIN.value
    assert result.verdict == "FELL_BACK"
    assert result.user_data_preserved is False, "the record really did move; the report must say so"
    assert result.chain_head_after == result.chain_head_before
    assert (sandbox / "installed" / "core.bin").read_bytes() == KNOWN_GOOD

    # control: the same runner without the move commits and preserves the record
    quiet = make_updater(
        sandbox, chain, sign_key, ring, policy, observer=lambda component, destination: VerificationOutcome.PASS
    )
    kept = quiet.run(spec(transaction_id="txn-0002", version=3))
    assert kept.verdict == "COMMITTED" and kept.user_data_preserved is True


def test_a_post_commit_rollback_refuses_to_overwrite_newer_user_data(
    updater: TransactionalUpdater, sandbox: Path, chain: hz_chain.UpdateChain
) -> None:
    """The update landed; the record is newer than it.  Rolling back would eat the record."""
    committed = updater.run(spec(known_good=False))
    assert committed.verdict == "COMMITTED"
    (sandbox / "userdata" / "note.txt").write_text("written after the update\n", encoding="utf-8")
    before = tree(sandbox / "userdata")
    observation = updater.rollback_committed_to_known_good(protect_newer_user_data=True)
    assert observation.applied is False and observation.code == hz_chain.USER_DATA_TOUCHED
    assert tree(sandbox / "userdata") == before
    assert chain.head_digest == committed.chain_head_after, "a refused rollback moved the head"
    # control: the same rollback with the guard stood down applies and still writes nothing there
    ok = updater.rollback_committed_to_known_good(protect_newer_user_data=False)
    assert ok.applied is True and ok.code == "ROLLED_BACK"
    assert ok.detail["user_data_written_by_rollback"] is False
    assert tree(sandbox / "userdata") == before


def test_two_live_runners_on_one_sandbox_share_the_retained_preimage(
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    """The retained payload is one slot per component, owned by the newest staging.

    A runner that staged earlier must not hand ``restore_component`` a digest the archive no
    longer matches: that would fail closed for a stale-reader reason and look like a corrupt
    sandbox.  ``rollback_manifest`` therefore re-reads the persisted manifest, so the older
    instance still describes what is on disk.
    """
    first = make_updater(sandbox, chain, sign_key, ring, policy)
    assert first.run(spec()).verdict == "COMMITTED"
    second = make_updater(sandbox, chain, sign_key, ring, policy)
    assert second.run(spec(transaction_id="txn-0002", version=3, files={"core.bin": b"v3\n"})).verdict == "COMMITTED"
    assert first.rollback_manifest == second.rollback_manifest
    assert (sandbox / "installed" / "core.bin").read_bytes() == b"v3\n"
    boundary = RecoveryBoundary(
        sandbox=sandbox,
        chain=chain,
        manifest=first.rollback_manifest,
        keys=[sign_key],
        ring=ring,
        policy=policy,
    )
    report = boundary.enter(primary_probe=lambda: False)
    assert report.verdict == "RECOVERED", report.render()
    assert (sandbox / "installed" / "core.bin").read_bytes() == b"staged core payload v2\n"


def test_a_tampered_staging_record_is_refused(updater: TransactionalUpdater, sandbox: Path) -> None:
    updater.run(spec())
    path = stage_record_path(sandbox, "txn-0001")
    assert path.is_file()
    assert load_stage_record(sandbox, "txn-0001").state == "COMMITTED"
    blob = json.loads(path.read_text(encoding="utf-8"))
    blob["state"] = "STAGED"
    path.write_text(json.dumps(blob, sort_keys=True), encoding="utf-8")
    with pytest.raises(TransactionRefused) as refused:
        load_stage_record(sandbox, "txn-0001")
    assert refused.value.fault.code == "HZ_TXN_STAGE_TAMPERED"


def test_a_nested_component_name_is_refused_with_hz042s_code(updater: TransactionalUpdater) -> None:
    with pytest.raises(TransactionRefused) as refused:
        updater.run(spec(files={"nested/core.bin": b"nope\n"}))
    assert refused.value.fault.code == "HZ_RECOVERY_NESTED_COMPONENT_UNSUPPORTED"


def test_a_sandbox_under_a_protected_segment_is_refused(
    tmp_path: Path, chain: hz_chain.UpdateChain, sign_key: hz_signing.SigningKey, ring: hz_signing.KeyRing
) -> None:
    """No test in this lane may aim a sandbox at a durable tree -- prove the guard bites."""
    live = tmp_path / "state" / "install"
    (live / "installed").mkdir(parents=True)
    (live / "installed" / "core.bin").write_bytes(KNOWN_GOOD)
    before = sorted(p.name for p in live.rglob("*"))
    with pytest.raises(Exception) as refused:
        TransactionalUpdater(sandbox=live, chain=chain, key=sign_key, ring=ring)
    assert "state" in str(refused.value)
    assert sorted(p.name for p in live.rglob("*")) == before, "the refusal still built a sandbox"
    # discriminating control: one segment over, the same construction is accepted
    fine = tmp_path / "elsewhere" / "install"
    (fine / "installed").mkdir(parents=True)
    runner = TransactionalUpdater(
        sandbox=fine, chain=hz_chain.UpdateChain(channel="developer"), key=sign_key, ring=ring
    )
    assert runner.sandbox == fine.resolve()


def test_a_result_cannot_claim_a_restore_it_did_not_measure(updater: TransactionalUpdater) -> None:
    result = updater.run(spec())
    payload = result.to_public_dict()
    with pytest.raises(ValueError) as refused:
        dataclasses.replace(result, destination_restored=True)
    assert "destination_restored" in str(refused.value)
    with pytest.raises(ValueError) as lied:
        dataclasses.replace(result, chain_head_after=result.chain_head_before)
    assert "head" in str(lied.value) or "user" in str(lied.value)
    with pytest.raises(ValueError):
        dataclasses.replace(result, user_data_preserved=not result.user_data_preserved)
    assert payload["boundary"]["state"] == AvailabilityState.NOT_CHECKED.value
    assert payload["applied"] is True


def test_a_step_report_cannot_record_a_failure_without_a_reason() -> None:
    with pytest.raises(ValueError):
        txn.StepReport("verify", VerificationOutcome.FAIL.value, "no fault attached")
    with pytest.raises(ValueError):
        txn.StepReport("verify", "MAYBE", "invented outcome")
    with pytest.raises(ValueError):
        txn.StepReport("teleport", "PASS", "not a phase")
    assert txn.StepReport("verify", VerificationOutcome.PASS.value, "observed").passed


# =========================================================================== #
# clause 3 -- installer through recovery
# =========================================================================== #


@pytest.fixture()
def installed(
    updater: TransactionalUpdater,
) -> TransactionalUpdater:
    """A sandbox with one committed known-good update; config journaled by HZ-002."""
    assert updater.run(spec()).verdict == "COMMITTED"
    return updater


@pytest.fixture()
def broken_primary(
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
    installed: TransactionalUpdater,
) -> TransactionalUpdater:
    """The state recovery exists for: a journaled apply whose bytes will not boot.

    The bad bytes get there through the journal, exactly as an update's would, so the guard
    under test is the journal's newer-writer rule and not an out-of-band write.
    """
    staged = installed.stage(spec(transaction_id="txn-0002", version=3, files={"core.bin": b"will not boot\n"}))
    installed.apply(staged, spec(transaction_id="txn-0002", version=3, files={"core.bin": b"will not boot\n"}))
    assert (sandbox / "installed" / "core.bin").read_bytes() == b"will not boot\n"
    return installed


def boundary_for(
    runner: TransactionalUpdater,
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
    **kw: object,
) -> RecoveryBoundary:
    return RecoveryBoundary(
        sandbox=sandbox,
        chain=chain,
        manifest=runner.rollback_manifest,
        keys=[sign_key],
        ring=ring,
        policy=policy,
        **kw,  # type: ignore[arg-type]
    )


def test_recovery_enumerates_available_known_good_entries(
    installed: TransactionalUpdater,
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    boundary = boundary_for(installed, sandbox, chain, sign_key, ring, policy)
    plan = boundary.plan(primary_probe=lambda: False)
    assert [e.name for e in plan.available_known_good] == ["herizon-0-2-0"]
    assert all(e.verification == "VERIFIED" for e in plan.available_known_good)
    baseline = [e for e in plan.entries if e.name == chain.baseline.name]
    assert baseline and baseline[0].usable is False, (
        "the installed baseline is the state the device is in, not a fallback"
    )
    assert "no envelope" in baseline[0].reason
    assert [e.name for e in plan.available_entries if e.kind == "restorable_config"] == ["core.bin"]
    assert plan.can_recover is True


def test_recovery_with_zero_available_entries_refuses_loudly(
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    """A device that never applied an update has nothing to fall back to.  Say so, loudly."""
    empty = RollbackManifest(
        root=str(sandbox.resolve()), package_identity="herizon-0.0.0", components=(), recorded_at=FROZEN
    )
    boundary = RecoveryBoundary(
        sandbox=sandbox, chain=chain, manifest=empty, keys=[sign_key], ring=ring, policy=policy
    )
    assert known_good_entries(chain, keys=[sign_key], ring=ring, policy=policy), "enumeration is not empty"
    assert boundary.plan(primary_probe=lambda: False).available_known_good == ()
    before = destination_digest(sandbox / "installed")
    user_before = tree(sandbox / "userdata")
    report = boundary.enter(primary_probe=lambda: False)
    assert report.verdict == "REFUSED"
    assert NO_KNOWN_GOOD_CODE in report.stopped_codes
    assert report.rows == () and report.boot_after == report.boot_before
    assert destination_digest(sandbox / "installed") == before
    assert tree(sandbox / "userdata") == user_before


def test_a_revoked_key_removes_the_entry_from_the_available_set(
    installed: TransactionalUpdater,
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    revoked_ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    """Discriminating control on enumeration: same chain, same code, different trust."""
    boundary = boundary_for(installed, sandbox, chain, sign_key, revoked_ring, policy)
    plan = boundary.plan(primary_probe=lambda: False)
    assert plan.available_known_good == ()
    unusable = [e for e in plan.entries if e.name == "herizon-0-2-0"]
    assert unusable and not unusable[0].usable and unusable[0].verification
    report = boundary.enter(primary_probe=lambda: False)
    assert report.verdict == "REFUSED" and NO_KNOWN_GOOD_CODE in report.stopped_codes


def test_recovery_is_only_reachable_when_the_primary_will_not_start(
    broken_primary: TransactionalUpdater,
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    boundary = boundary_for(broken_primary, sandbox, chain, sign_key, ring, policy)
    held = digest_of_file(sandbox / "installed" / "core.bin")
    healthy = boundary.enter(primary_probe=lambda: True)
    assert healthy.verdict == "REFUSED" and PRIMARY_STARTS_CODE in healthy.stopped_codes
    assert healthy.rows == () and healthy.boot_after == healthy.boot_before
    assert digest_of_file(sandbox / "installed" / "core.bin") == held, "a refusal overwrote the file"

    broken = boundary.enter(primary_probe=lambda: False)
    assert broken.verdict == "RECOVERED", broken.render()
    assert broken.boot_after != broken.boot_before
    assert digest_of_file(sandbox / "installed" / "core.bin") != held
    assert (sandbox / "installed" / "core.bin").read_bytes() == b"staged core payload v2\n"

    with pytest.raises(rec.RecoveryRefused) as refused:
        boundary.enter(primary_probe="not callable")  # type: ignore[arg-type]
    assert refused.value.fault.code == "HZ_RECOVERY_NO_PRIMARY_PROBE"


def test_recovery_restores_configuration_and_leaves_user_and_journal_data_alone(
    broken_primary: TransactionalUpdater,
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    boundary = boundary_for(broken_primary, sandbox, chain, sign_key, ring, policy)
    user_before = tree(sandbox / "userdata")
    journal_names = sorted(p.name for p in (sandbox / "journal").glob("*.jsonl"))
    journal_before = {name: len(RollbackLedger(sandbox / "journal" / name).read()) for name in journal_names}
    config_digests = {
        name: digest_of_file(sandbox / "installed" / name)
        for name in sorted(p.name for p in (sandbox / "installed").iterdir() if p.name != "settings.conf")
    }
    report = boundary.enter(primary_probe=lambda: False)
    assert report.verdict == "RECOVERED" and report.verdict in RECOVERY_VERDICTS
    assert report.user_data_preserved is True
    assert tree(sandbox / "userdata") == user_before
    assert report.user_data_before.digest_identical(report.user_data_after)
    assert report.restored_components == ("core.bin",)
    after = {name: len(RollbackLedger(sandbox / "journal" / name).read()) for name in journal_names}
    assert sorted(after) == sorted(journal_before)
    assert all(after[name] >= journal_before[name] for name in after), "a journal lost rows"
    assert (sandbox / "installed" / "settings.conf").read_bytes() == b"theme=light\n"
    assert config_digests["core.bin"] != digest_of_file(sandbox / "installed" / "core.bin")
    assert json.loads(json.dumps(report.to_public_dict()))["verdict"] == "RECOVERED"


def test_a_recovery_that_finds_newer_journal_data_stops_and_reports(
    broken_primary: TransactionalUpdater,
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    """The same boundary with no newer row recovers first -- then the newer row stops it.

    Ordering the control before the interference is what makes the refusal attributable: the
    journal is append-only, so once another writer's row exists it exists for good, and the
    only way to show the *row* is what blocks the recovery is to run both sides of it.
    """
    boundary = boundary_for(broken_primary, sandbox, chain, sign_key, ring, policy)
    control = boundary.enter(primary_probe=lambda: False)
    assert control.verdict == "RECOVERED", control.render()
    assert control.restored_components == ("core.bin",)
    recovered = digest_of_file(sandbox / "installed" / "core.bin")

    ledger_held = newer_writer(sandbox, "core.bin", b"their newer config\n")
    held = digest_of_file(sandbox / "installed" / "core.bin")
    assert held == ledger_held != recovered
    user_before = tree(sandbox / "userdata")

    report = boundary.enter(primary_probe=lambda: False)
    assert report.verdict == "REFUSED"
    assert report.stopped_for_newer_journal is True
    assert NEWER_JOURNAL_CODE in report.stopped_codes
    assert report.rows == (), "the preflight must stop before any component is restored"
    assert digest_of_file(sandbox / "installed" / "core.bin") == held, "the newer writer's bytes were overwritten"
    assert tree(sandbox / "userdata") == user_before
    assert report.boot_after == report.boot_before


def test_a_missing_retained_preimage_makes_the_component_unusable_and_stops_recovery(
    broken_primary: TransactionalUpdater,
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    """The preflight's path knowledge is HZ-002's, and this proves it lines up.

    Deleting the retained ``pre`` payload is the one thing that makes a restore have to invent
    bytes.  The enumeration must call the component unusable, the recovery must refuse, and
    ``restore_component`` -- which owns the real lookup -- must refuse for the same reason.  If
    this lane had guessed at the archive path, the two verdicts would disagree.
    """
    boundary = boundary_for(broken_primary, sandbox, chain, sign_key, ring, policy)
    entry = broken_primary.rollback_manifest.component("core.bin")
    assert entry is not None
    archive = Path(entry.journal).parent / "core.bin.payloads" / "pre"
    assert archive.is_file()
    held_before = digest_of_file(sandbox / "installed" / "core.bin")
    archive.unlink()

    unusable = [row for row in boundary.config_entries() if row.name == "core.bin"]
    assert [row.verification for row in unusable] == ["PAYLOAD_ABSENT"]
    assert unusable[0].usable is False
    report = boundary.enter(primary_probe=lambda: False)
    assert report.verdict == "REFUSED"
    assert "HZ_ROLLBACK_NO_RETAINED_PAYLOAD" in report.stopped_codes or NO_KNOWN_GOOD_CODE in report.stopped_codes
    assert digest_of_file(sandbox / "installed" / "core.bin") == held_before
    direct = restore_component(broken_primary.rollback_manifest, "core.bin", actor="installer")
    assert direct.refused and direct.fault is not None
    assert direct.fault.code == "HZ_ROLLBACK_NO_RETAINED_PAYLOAD"


def test_a_refused_recovery_cannot_move_the_boot_record(
    broken_primary: TransactionalUpdater,
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    boundary = boundary_for(broken_primary, sandbox, chain, sign_key, ring, policy)
    report = boundary.enter(primary_probe=lambda: True)
    assert report.boot_after == report.boot_before
    with pytest.raises(ValueError) as refused:
        dataclasses.replace(report, boot_after="known-good:lied")
    assert "boot record" in str(refused.value)


def test_a_recovery_cannot_claim_recovered_over_changed_user_data(
    broken_primary: TransactionalUpdater,
    sandbox: Path,
    chain: hz_chain.UpdateChain,
    sign_key: hz_signing.SigningKey,
    ring: hz_signing.KeyRing,
    policy: hz_signing.VerificationPolicy,
) -> None:
    boundary = boundary_for(broken_primary, sandbox, chain, sign_key, ring, policy)
    report = boundary.enter(primary_probe=lambda: False)
    assert report.verdict == "RECOVERED"
    moved = rec.inventory_state(sandbox / "userdata", captured_at=FROZEN)
    (sandbox / "userdata" / "later.txt").write_text("newer\n", encoding="utf-8")
    after = rec.inventory_state(sandbox / "userdata", captured_at=FROZEN)
    assert not moved.digest_identical(after)
    with pytest.raises(ValueError) as refused:
        dataclasses.replace(report, user_data_before=moved, user_data_after=after, verdict="RECOVERED")
    assert "user data" in str(refused.value)


# =========================================================================== #
# the gate: NOT_CHECKED cannot render as PASS
# =========================================================================== #


def test_not_checked_is_a_non_success_state_by_contract() -> None:
    assert AvailabilityState.NOT_CHECKED.value in NON_SUCCESS_STATES
    assert "NOT_CHECKED" in rec.GATE_VERDICTS
    assert "NOT_CHECKED" in txn.TRANSACTION_VERDICTS
    assert hz_chain.ARTIFACT_AXIS["state"] == AvailabilityState.NOT_CHECKED.value


def test_the_gate_cannot_be_built_claiming_pass_over_unclosed_rows() -> None:
    with pytest.raises(ValueError) as refused:
        Hz070Gate(rows=UNCLOSED_REQUIREMENTS, verdict="PASS")
    assert "can never be reported as PASS" in str(refused.value)
    gate = hz070_gate()
    assert gate.verdict == "NOT_CHECKED" and gate.exit_status == 1
    assert gate.pass_renders_forbidden is False
    for row in UNCLOSED_REQUIREMENTS:
        assert row.command.strip(), f"{row.requirement} names no closing command"
        assert not row.evidence.strip()
        assert row.success is False
    rendered = gate.render()
    assert "NOT_CHECKED" in rendered and "\nPASS" not in rendered


def test_a_not_checked_row_without_a_closing_command_cannot_be_written() -> None:
    with pytest.raises(ValueError):
        GateRow(requirement="x", verdict="NOT_CHECKED", reason="needs hardware")
    with pytest.raises(ValueError):
        GateRow(requirement="x", verdict="NOT_CHECKED", reason="needs hardware", command="run it", evidence="a log")
    with pytest.raises(ValueError):
        GateRow(requirement="x", verdict="PASS", reason="observed")
    assert GateRow(requirement="x", verdict="PASS", reason="observed", evidence="digest matched").success is True


def test_a_closed_local_row_still_leaves_the_gate_not_checked() -> None:
    closed = GateRow(
        requirement="HZ-070 local behaviour",
        verdict="PASS",
        reason="every rule above ran in-process",
        evidence="tests/hz/test_preview_recovery.py",
    )
    gate = hz070_gate([closed])
    assert gate.verdict == "NOT_CHECKED" and gate.unclosed
    assert gate.rows[0].success is True
    assert Hz070Gate(rows=(closed,), verdict="PASS").exit_status == 0
    failing = GateRow(requirement="HZ-070 local behaviour", verdict="FAIL", reason="a rule broke")
    assert Hz070Gate.compute((closed, failing)) == "FAIL"
    with pytest.raises(ValueError):
        Hz070Gate(rows=(), verdict="NOT_CHECKED")


def _expected_gate_verdict(gate: Hz070Gate) -> str:
    """This file's own checker, whose expectation is a module value so it can be perturbed."""
    assert gate.verdict == _EXPECTED_GATE_VERDICT, (
        f"the HZ-070 gate says {gate.verdict!r}, this file expects "
        f"{_EXPECTED_GATE_VERDICT!r}; unclosed rows are {list(gate.unclosed)}"
    )
    return _EXPECTED_GATE_VERDICT


def test_the_gate_cannot_be_satisfied_by_a_mutated_expectation() -> None:
    """A check that cannot fail is worse than no check.

    ``_EXPECTED_GATE_VERDICT`` is this file's expectation of its own checker.  Flipping it to
    ``PASS`` must make the assertion fail; restoring it must make it pass again.  If the
    assertion survived the flip, every gate test above would be decoration.
    """
    global _EXPECTED_GATE_VERDICT
    gate = hz070_gate()
    assert _expected_gate_verdict(gate) == "NOT_CHECKED"
    original = _EXPECTED_GATE_VERDICT
    _EXPECTED_GATE_VERDICT = "PASS"
    try:
        with pytest.raises(AssertionError) as caught:
            _expected_gate_verdict(gate)
        assert "NOT_CHECKED" in str(caught.value)
    finally:
        _EXPECTED_GATE_VERDICT = original
    assert _expected_gate_verdict(gate) == "NOT_CHECKED"


# =========================================================================== #
# lane rules that apply to all three modules
# =========================================================================== #


def test_the_three_modules_are_stdlib_only_and_310_clean() -> None:
    """No third-party import, no StrEnum, no ``except*``, no PEP 695 alias."""
    allowed_roots = {
        "__future__",
        "li",
        "json",
        "re",
        "dataclasses",
        "datetime",
        "enum",
        "pathlib",
        "typing",
    }
    for module in (twin, txn, rec):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "from __future__ import annotations" in source, module.__name__
        assert "StrEnum" not in source and "except*" not in source, module.__name__
        assert "\ntype " not in source, module.__name__
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] in allowed_roots, f"{module.__name__}: {node.module}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] in allowed_roots, f"{module.__name__}: {alias.name}"


def test_nothing_was_written_outside_the_sandbox(
    installed: TransactionalUpdater, workspace_root: str, make_step, make_authority  # noqa: ANN001
) -> None:
    preview_plan(
        Plan(plan_id="p", request_id="r", steps=(make_step("s-01"),)),
        model=DETERMINISTIC_TWIN,
        authority=make_authority(),
    )
    repo = Path(__file__).resolve().parents[2]
    assert str(installed.sandbox).startswith(str(Path(workspace_root).parent))
    assert repo not in installed.sandbox.parents and repo != installed.sandbox, (
        "a sandbox inside the repository could reach state/"
    )
    durable = repo / "state"
    assert durable.is_dir()
    for name in ("conversations.sqlite3", "projects.sqlite3"):
        assert (durable / name).is_file(), f"{name} disappeared from the operator's state tree"
    for candidate in ("installed", "journal", "checkpoints", "staged", "chain", "userdata"):
        assert (installed.sandbox / candidate).is_dir(), candidate


def test_the_offline_guard_applied_to_this_file_is_live() -> None:
    """Prove the autouse patch bites, so "offline" is not a claim about a fixture nobody used."""
    import socket

    with pytest.raises(AssertionError) as refused:
        socket.create_connection(("example.invalid", 443), timeout=1)
    assert "network socket" in str(refused.value)
    with pytest.raises(AssertionError):
        socket.getaddrinfo("example.invalid", 443)


def test_hz070_reuses_the_windows_lane_and_baseline_guards_verbatim(sandbox: Path) -> None:
    """The write-scope guard is the same function the Windows lane's recovery uses.

    :data:`li.windows_lane.recovery.PROTECTED_WRITE_SEGMENTS` and
    :func:`li.baseline.rollback.assert_not_live_target` are what stand between this lane and
    the operator's trees; a second rule of our own would be the defect.
    """
    assert assert_disposable_root(sandbox) == sandbox.resolve()
    with pytest.raises(Exception) as refused:
        assert_disposable_root(sandbox.parent / "state")
    assert "state" in str(refused.value)
    assert str(sandbox).startswith(str(sandbox.parent))
    module_source = Path(rec.__file__).read_text(encoding="utf-8")
    assert "from li.windows_lane.recovery import" in module_source
    assert "assert_not_live_target" in Path(txn.__file__).read_text(encoding="utf-8")
    assert "restore_component" in Path(txn.__file__).read_text(encoding="utf-8")
