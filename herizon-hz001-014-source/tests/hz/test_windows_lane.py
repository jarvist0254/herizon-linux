"""HZ-039..HZ-043 -- the Herizon Windows lane's own test module.

Everything here runs offline, writes only under ``tmp_path``, never launches the installed
package or any operator-owned process, never loads a model and never touches a GPU.  The
lane's whole purpose is honest verdicts, so several tests below assert that a *clean
looking* claim is refused: an installed PASS with no installed run behind it, a blank
matrix cell, a cache hit rendered as success while marked unavailable, a recovery that
moved the boot pointer after refusing, a wrapper that grew an enqueue method.
"""
from __future__ import annotations

import ast
import hashlib
import socket
from pathlib import Path

import pytest

from li.hz.availability import AVAILABILITY_STATES, AvailabilityState, NON_SUCCESS_STATES
from li.hz.receipt import ActionReceipt, VerificationOutcome
from li.resources.admission import (
    CPU_MIN_CORES,
    CPU_MIN_THREADS,
    FAILURE_CLASS_AUTHORITY,
    Admission,
    AdmissionRequest,
    HostMeasurement,
    Placement,
    evaluate_admission,
)
from li.windows_lane import contention as ct
from li.windows_lane import factory as fy
from li.windows_lane import offline as off
from li.windows_lane import packaged as pk
from li.windows_lane import recovery as rc

REPO_ROOT = Path(__file__).resolve().parents[2]
FROZEN = "2026-09-24T00:00:00+00:00"
FROZEN_LATER = "2026-09-24T00:00:05+00:00"

# ======================================================================================
# shared helpers
# ======================================================================================


def dev_identity() -> pk.PackageIdentity:
    return pk.PackageIdentity(
        kind="dev_tree",
        label="herizon-hz001-014-source (dev tree)",
        root=str(REPO_ROOT),
        sha256="a" * 64,
        version="source-tree",
    )


def make_receipt(**overrides) -> ActionReceipt:
    fields = dict(
        schema_version=1,
        task_id="hz040-desktop",
        action_id="action-0001",
        capability="resources.admission",
        request_digest="sha256:" + ("b" * 64),
        effect_state="observed",
        target_ref="registered-app://local-intelligence",
        started_at=FROZEN,
        finished_at=FROZEN,
        observation_refs=("evidence/admission-decision",),
        verification=VerificationOutcome.PASS,
    )
    fields.update(overrides)
    return ActionReceipt(**fields)


def requests_for_profile(rows=("desktop", "ide", "tournament", "voice")) -> dict:
    """Desktop and voice need no card; IDE and tournament do."""
    out = {}
    for row in rows:
        needs_gpu = row in ("ide", "tournament")
        out[row] = AdmissionRequest(
            cpu_threads=4,
            ram_bytes=2 * 2**30,
            vram_bytes=4 * 2**30 if needs_gpu else 0,
            disk_bytes=2**30,
            transfer_bytes=2**20,
            batch=1,
            task_id=f"hz040-{row}",
            gpu_required=needs_gpu,
        )
    return out


def workloads_for(requests: dict) -> list[ct.ContentionWorkload]:
    return [
        ct.ContentionWorkload(
            row=row,
            request=request,
            gpu_optional=row in ("desktop", "voice"),
            expected_units=1,
            target_latency_ms=500,
        )
        for row, request in requests.items()
    ]


def admit_at(profile: ct.HostProfile):
    host = profile.host

    def _admit(request: AdmissionRequest) -> Admission:
        return evaluate_admission(request, host, now=FROZEN_LATER, max_age_seconds=600)

    return _admit


def build_matrix(profile: ct.HostProfile, **kwargs) -> ct.ContentionMatrix:
    requests = kwargs.pop("requests", None) or requests_for_profile()
    admit = kwargs.pop("admit", None) or admit_at(profile)
    evidence_kind = kwargs.pop("evidence_kind", "declared-profile")
    return ct.build_contention_matrix(
        workloads_for(requests),
        ct.ContentionProbes(admit=admit, **kwargs),
        profile=profile,
        evidence_kind=evidence_kind,
    )


# ======================================================================================
# HZ-039 -- installed integrated acceptance
# ======================================================================================


class TestHZ039Surfaces:
    def test_every_declared_surface_reads_from_the_dev_tree(self):
        surfaces = pk.collect_dev_tree_surfaces()
        assert set(surfaces) == {
            "capability_ids",
            "contract_versions",
            "model_route_ids",
            "schema_versions",
        }
        for name, values in surfaces.items():
            assert values, f"surface {name} read empty from the dev tree"
            assert all(isinstance(item, str) and item.strip() for item in values)

    def test_capability_surface_comes_from_the_broker_discover(self):
        from li.capabilities.broker import CapabilityBroker

        expected = tuple(sorted(row["capability_id"] for row in CapabilityBroker().discover()))
        assert pk.collect_dev_tree_surfaces()["capability_ids"] == expected

    def test_surface_names_are_unique_and_evidence_addressable(self):
        names = [surface.name for surface in pk.DEFAULT_SURFACES]
        assert len(names) == len(set(names))
        for surface in pk.DEFAULT_SURFACES:
            assert surface.evidence_ref.startswith("surface://")

    def test_the_factory_envelope_literal_this_lane_pins_is_still_in_the_bridge(self):
        """Drift guard: the contract string is pinned here and asserted against source."""
        source = (REPO_ROOT / "li" / "factory_adapter.py").read_text(encoding="utf-8")
        assert pk.FACTORY_TASK_ENVELOPE_SCHEMA in source

    def test_a_surface_that_produces_junk_is_refused_not_recorded(self):
        dupe = pk.Surface(
            name="bad", kind="capability_ids", collect=lambda: ["ok", "ok"],
            evidence_ref="surface://test/bad",
        )
        with pytest.raises(ValueError, match="duplicate"):
            dupe.read()
        blank = pk.Surface(
            name="blank", kind="capability_ids", collect=lambda: ["  "],
            evidence_ref="surface://test/blank",
        )
        with pytest.raises(ValueError, match="non-string"):
            blank.read()


class TestHZ039RefusesWithoutInstalledEvidence:
    def test_no_evidence_makes_every_row_not_checked_with_the_exact_reason(self):
        report = pk.build_parity_report(
            dev_identity=dev_identity(),
            installed_identity=pk.declared_installed_identity(),
            dev_surfaces=pk.collect_dev_tree_surfaces(),
        )
        assert report.overall == pk.NOT_CHECKED
        assert report.evidence_backed is False
        assert len(report.rows) == len(pk.DEFAULT_SURFACES)
        for row in report.rows:
            assert row.verdict == pk.NOT_CHECKED
            assert row.reason == pk.NO_INSTALLED_EVIDENCE_REASON
            assert row.installed_values is None

    def test_the_gate_reports_the_not_checked_count_rather_than_a_colour(self):
        report = pk.build_parity_report(
            dev_identity=dev_identity(),
            installed_identity=pk.declared_installed_identity(),
            dev_surfaces=pk.collect_dev_tree_surfaces(),
        )
        gate = pk.hz039_gate(report)
        assert gate["row_counts"][pk.NOT_CHECKED] == len(report.rows)
        assert gate["installed_run_exercised"] is False
        assert gate["exit_status"] == 1

    def test_a_pass_overall_cannot_be_constructed_without_evidence(self):
        rows = pk.build_parity_report(
            dev_identity=dev_identity(),
            installed_identity=pk.declared_installed_identity(),
            dev_surfaces=pk.collect_dev_tree_surfaces(),
        ).rows
        with pytest.raises(pk.ParityContractError):
            pk.ParityReport(
                dev_identity=dev_identity(),
                installed_identity=pk.declared_installed_identity(),
                rows=rows,
                overall=pk.PASS,
                evidence=None,
                package_identity_check=None,
                generated_at=FROZEN,
            )

    def test_a_row_cannot_claim_pass_with_an_absent_installed_side(self):
        with pytest.raises(pk.ParityContractError, match="unobserved installed side"):
            pk.ParityRow(
                surface="capability_ids", kind="capability_ids",
                dev_values=("files.open",), installed_values=None,
                verdict=pk.PASS, reason="asserted without evidence",
                evidence_ref="surface://test",
            )

    def test_a_pass_row_must_be_exactly_equal(self):
        with pytest.raises(pk.ParityContractError):
            pk.ParityRow(
                surface="capability_ids", kind="capability_ids",
                dev_values=("files.open", "speak_local"),
                installed_values=("files.open",),
                verdict=pk.PASS, reason="close enough",
                evidence_ref="surface://test", missing=("speak_local",),
            )


class TestHZ039InstalledEvidenceRefusal:
    def test_collection_refuses_by_default(self):
        calls: list[object] = []

        def collector(surfaces):
            calls.append(surfaces)
            return {}

        with pytest.raises(pk.InstalledEvidenceRefusal) as refused:
            pk.collect_installed_evidence(
                pk.declared_installed_identity(), collector=collector
            )
        assert refused.value.code == "HZ_INSTALLED_EVIDENCE_NOT_AUTHORIZED"
        assert calls == [], "the collector ran although nobody authorized it"

    def test_collection_refuses_a_non_true_authorization_flag(self):
        for not_really in (1, "yes", None, 0):
            with pytest.raises(pk.InstalledEvidenceRefusal) as refused:
                pk.collect_installed_evidence(
                    pk.declared_installed_identity(),
                    authorized=not_really,
                    collector=lambda surfaces: {"capability_ids": ["files.open"]},
                )
            assert refused.value.code == "HZ_INSTALLED_EVIDENCE_NOT_AUTHORIZED"

    def test_even_authorized_it_refuses_without_an_operator_collector(self):
        with pytest.raises(pk.InstalledEvidenceRefusal) as refused:
            pk.collect_installed_evidence(
                pk.declared_installed_identity(), authorized=True
            )
        assert refused.value.code == "HZ_INSTALLED_EVIDENCE_NO_COLLECTOR"

    def test_authorized_and_collected_evidence_graduates_the_rows(self):
        dev = pk.collect_dev_tree_surfaces()

        def collector(surfaces):
            return {surface.name: list(dev[surface.name]) for surface in surfaces}

        evidence = pk.collect_installed_evidence(
            pk.declared_installed_identity(),
            authorized=True,
            collector=collector,
            source="installed-run://operator-session-2026-09-24",
            captured_at=FROZEN,
        )
        report = pk.build_parity_report(
            dev_identity=dev_identity(),
            installed_identity=evidence.identity,
            dev_surfaces=dev,
            evidence=evidence,
        )
        assert report.overall == pk.PASS
        assert all(row.verdict == pk.PASS for row in report.rows)
        assert report.evidence_backed is True
        assert pk.hz039_gate(report)["installed_run_exercised"] is True

    def test_incomplete_evidence_is_refused_rather_than_recorded_as_a_run(self):
        dev = pk.collect_dev_tree_surfaces()
        with pytest.raises(pk.InstalledEvidenceRefusal) as refused:
            pk.collect_installed_evidence(
                pk.declared_installed_identity(),
                authorized=True,
                collector=lambda surfaces: {
                    "capability_ids": list(dev["capability_ids"]),
                },
                source="installed-run://partial",
                captured_at=FROZEN,
            )
        assert refused.value.code == "HZ_INSTALLED_EVIDENCE_INCOMPLETE"

    def test_undeclared_surface_in_evidence_is_refused(self):
        dev = pk.collect_dev_tree_surfaces()

        def collector(surfaces):
            return {
                **{surface.name: list(dev[surface.name]) for surface in surfaces},
                "undeclared_surface": ["x"],
            }

        with pytest.raises(pk.InstalledEvidenceRefusal) as refused:
            pk.collect_installed_evidence(
                pk.declared_installed_identity(), authorized=True, collector=collector,
                source="installed-run://test", captured_at=FROZEN,
            )
        assert refused.value.code == "HZ_INSTALLED_EVIDENCE_UNDECLARED_SURFACE"

    def test_evidence_must_be_attributed_to_the_identity_it_observed(self):
        dev = pk.collect_dev_tree_surfaces()
        other = pk.PackageIdentity(
            kind="installed", label="a different build", root=r"D:\other\App.exe",
            sha256="c" * 64, version="0.0.2", size_bytes=1,
        )
        evidence = pk.collect_installed_evidence(
            other,
            authorized=True,
            collector=lambda surfaces: {
                surface.name: list(dev[surface.name]) for surface in surfaces
            },
            source="installed-run://other",
            captured_at=FROZEN,
        )
        with pytest.raises(pk.ParityContractError, match="different package"):
            pk.build_parity_report(
                dev_identity=dev_identity(),
                installed_identity=pk.declared_installed_identity(),
                dev_surfaces=dev,
                evidence=evidence,
            )

    def test_a_dev_tree_identity_cannot_evidence_the_installed_side(self):
        with pytest.raises(ValueError, match="installed identity"):
            pk.InstalledEvidence(
                identity=dev_identity(), surfaces={"capability_ids": ("files.open",)},
                captured_at=FROZEN, collector="me",
                source="installed-run://nope",
            )

    def test_source_only_evidence_is_not_an_installed_run(self):
        with pytest.raises(ValueError, match="installed-run://"):
            pk.InstalledEvidence(
                identity=pk.declared_installed_identity(),
                surfaces={"capability_ids": ("files.open",)},
                captured_at=FROZEN, collector="me",
                source="mock-run://dev-tree-import",
            )


class TestHZ039InstalledSideGrading:
    def _evidence(self, surfaces):
        return pk.InstalledEvidence(
            identity=pk.declared_installed_identity(),
            surfaces=surfaces,
            captured_at=FROZEN,
            collector="test",
            source="installed-run://test",
        )

    def test_installed_missing_a_capability_is_a_fail_not_a_note(self):
        dev = pk.collect_dev_tree_surfaces()
        short = list(dev["capability_ids"])[:-1]
        report = pk.build_parity_report(
            dev_identity=dev_identity(),
            installed_identity=pk.declared_installed_identity(),
            dev_surfaces=dev,
            evidence=self._evidence(
                {**{name: list(values) for name, values in dev.items()},
                 "capability_ids": short}
            ),
        )
        row = report.row("capability_ids")
        assert row.verdict == pk.FAIL
        assert row.missing == (dev["capability_ids"][-1],)
        assert report.overall == pk.FAIL

    def test_installed_declaring_extra_is_partial_not_pass(self):
        dev = pk.collect_dev_tree_surfaces()
        report = pk.build_parity_report(
            dev_identity=dev_identity(),
            installed_identity=pk.declared_installed_identity(),
            dev_surfaces=dev,
            evidence=self._evidence(
                {**{name: list(values) for name, values in dev.items()},
                 "capability_ids": list(dev["capability_ids"]) + ["ghost.capability"]}
            ),
        )
        row = report.row("capability_ids")
        assert row.verdict == pk.PARTIAL
        assert row.extra == ("ghost.capability",)
        assert report.overall == pk.PARTIAL

    def test_identity_hashing_is_not_behavioural_evidence(self, tmp_path):
        package = tmp_path / "App.exe"
        package.write_bytes(b"stub package bytes")
        digest = hashlib.sha256(package.read_bytes()).hexdigest()
        identity = pk.PackageIdentity(
            kind="installed", label="disposable package", root=str(package),
            sha256=digest, version="0.0.1", size_bytes=package.stat().st_size,
        )
        check = pk.check_package_identity(identity, path=package)
        assert check.matched is True and check.readable is True
        assert check.to_public_dict()["certifies_behaviour"] is False
        report = pk.build_parity_report(
            dev_identity=dev_identity(),
            installed_identity=identity,
            dev_surfaces=pk.collect_dev_tree_surfaces(),
            package_identity_check=check,
        )
        assert report.overall == pk.NOT_CHECKED, (
            "matching bytes on disk prove identity, not installed behaviour"
        )
        assert pk.hz039_gate(report)["identity_verified"] is True
        assert pk.hz039_gate(report)["installed_run_exercised"] is False

    def test_declared_installed_identity_matches_the_facts_this_lane_was_handed(self):
        identity = pk.declared_installed_identity()
        assert identity.size_bytes == 245_625_344
        assert identity.sha256 == (
            "00ccacd08eee65dc93744cb07f56490190adcd18586357c7da18a4aacdb5c281"
        )
        assert identity.sha256 == pk.INSTALLED_SHA256
        assert Path(identity.root).name == "Local Intelligence.exe"

    def test_installed_identity_requires_a_declared_size(self):
        with pytest.raises(ValueError, match="size"):
            pk.PackageIdentity(
                kind="installed", label="no size", root=r"D:\App.exe",
                sha256="d" * 64, version="1", size_bytes=None,
            )

    def test_the_lane_never_reached_the_installed_path(self):
        source = (REPO_ROOT / "li" / "windows_lane" / "packaged.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                root = (getattr(node, "module", None) or node.names[0].name).split(".")[0]
                assert root not in {"subprocess", "threading", "queue", "asyncio", "socket"}


# ======================================================================================
# HZ-040 -- resource contention matrix
# ======================================================================================


class TestHZ040GridShape:
    def test_the_grid_is_rows_times_columns_with_no_blank(self):
        matrix = build_matrix(ct.profile_by_name("gpu_full"))
        assert len(matrix.cells) == len(ct.CONTENTION_ROWS) * len(ct.CONTENTION_COLUMNS)
        for row in ct.CONTENTION_ROWS:
            for column in ct.CONTENTION_COLUMNS:
                cell = matrix.cell(row, column)
                assert cell.verdict in ct.CELL_VERDICTS
                assert cell.reason.strip()
                assert cell.evidence_ref.strip()

    def test_a_missing_cell_is_a_construction_error(self):
        matrix = build_matrix(ct.profile_by_name("gpu_full"))
        trimmed = tuple(cell for cell in matrix.cells if cell.row != "voice")
        with pytest.raises(ct.ContentionMatrixError, match="never filled"):
            ct.ContentionMatrix(
                profile=matrix.profile, evidence_kind=matrix.evidence_kind,
                cells=trimmed, admissions=matrix.admissions,
                workloads=matrix.workloads, built_at=FROZEN,
            )

    def test_a_blank_verdict_is_a_construction_error(self):
        with pytest.raises(ct.ContentionMatrixError, match="no verdict"):
            ct.Cell(row="desktop", column="admission", verdict="", reason="blank",
                    evidence_ref="admission://x")
        with pytest.raises(ct.ContentionMatrixError, match="not one of"):
            ct.Cell(row="desktop", column="admission", verdict="GREEN", reason="colour",
                    evidence_ref="admission://x")
        with pytest.raises(ct.ContentionMatrixError, match="no reason"):
            ct.Cell(row="desktop", column="admission", verdict="PASS", reason="  ",
                    evidence_ref="admission://x")

    def test_a_partially_declared_row_set_is_refused(self):
        requests = requests_for_profile(("desktop", "ide"))
        with pytest.raises(ct.ContentionMatrixError, match="exactly the declared rows"):
            ct.build_contention_matrix(
                workloads_for(requests),
                ct.ContentionProbes(admit=admit_at(ct.profile_by_name("gpu_full"))),
                profile=ct.profile_by_name("gpu_full"),
            )

    def test_every_availability_state_maps_to_a_cell_verdict(self):
        assert AVAILABILITY_STATES == frozenset(ct.CELL_CODE_BY_ADMISSION_STATE)
        for state in AVAILABILITY_STATES:
            verdict = ct.admission_cell_verdict_for_state(AvailabilityState(state))
            assert verdict in ct.CELL_VERDICTS

    def test_the_admission_source_is_the_only_thing_read(self):
        calls: list[str] = []

        def spy_admit(request: AdmissionRequest) -> Admission:
            calls.append(request.task_id)
            return admit_at(ct.profile_by_name("gpu_full"))(request)

        ct.build_contention_matrix(
            workloads_for(requests_for_profile()),
            ct.ContentionProbes(admit=spy_admit),
            profile=ct.profile_by_name("gpu_full"),
        )
        assert sorted(calls) == sorted(f"hz040-{row}" for row in ct.CONTENTION_ROWS)

    def test_an_admission_not_bound_to_the_row_request_is_refused(self):
        other = AdmissionRequest(
            cpu_threads=1, ram_bytes=1, vram_bytes=1, disk_bytes=1, transfer_bytes=1,
            batch=1, task_id="someone-else",
        )

        def misattribute(request: AdmissionRequest) -> Admission:
            return evaluate_admission(
                other, ct.profile_by_name("gpu_full").host,
                now=FROZEN_LATER, max_age_seconds=600,
            )

        with pytest.raises(ct.ContentionMatrixError, match="ATTRIBUTION"):
            ct.build_contention_matrix(
                workloads_for(requests_for_profile()),
                ct.ContentionProbes(admit=misattribute),
                profile=ct.profile_by_name("gpu_full"),
            )


class TestHZ040Section52Floor:
    def test_the_floor_values_are_the_admission_modules_own_constants(self):
        assert ct.CPU_MIN_CORES == CPU_MIN_CORES
        assert ct.CPU_MIN_THREADS == CPU_MIN_THREADS
        assert ct.CPU_FLOOR_CODE == "HZ_RESOURCE_CPU_FLOOR_BELOW_MINIMUM"

    def test_cpu_min_profile_admits_no_gpu_at_all(self):
        profile = ct.profile_by_name("cpu_min")
        assert profile.below_floor is True
        assert profile.gpu_present is True, "the card is there; the floor still refuses it"
        audit = ct.audit_section_5_2_floor(profile, admit_at(profile), ct.gpu_requests_for())
        assert audit.gpu_admitted == 0
        assert audit.gpu_refused == len(ct.CONTENTION_ROWS)
        assert audit.floor_respected is True
        assert audit.refusal_codes == (ct.CPU_FLOOR_CODE,)
        matrix = build_matrix(profile)
        assert matrix.gpu_admitted_rows() == []
        for row in ct.CONTENTION_ROWS:
            admission = matrix.admissions[row]
            assert admission.placement is not Placement.GPU
            if matrix.workloads[row].request.needs_gpu:
                assert admission.state.value in NON_SUCCESS_STATES
                assert admission.state is AvailabilityState.UNAVAILABLE
                assert admission.terminal_reason == ct.TERMINAL_REASON_RESOURCE_CONTENTION
        # text-capable paths still run below the floor, but never silently
        for row in ("desktop", "voice"):
            assert matrix.admissions[row].placement is Placement.TEXT_ONLY
            assert matrix.cell(row, "admission").verdict == ct.PARTIAL
            assert ct.CPU_FLOOR_CODE in matrix.cell(row, "admission").reason

    def test_a_source_that_grants_gpu_below_the_floor_cannot_be_tabulated(self):
        profile = ct.profile_by_name("cpu_min")

        def illegal(request: AdmissionRequest) -> Admission:
            return Admission(
                state=AvailabilityState.AVAILABLE, code="HZ_RESOURCE_ADMITTED_GPU",
                reason="granted anyway", placement=Placement.GPU, measured=True,
                request_digest=request.request_digest, granted_batch=request.batch,
                decision=profile.host,
            )

        with pytest.raises(ct.FloorViolation, match="FLOOR_BROKEN"):
            ct.build_contention_matrix(
                workloads_for(requests_for_profile()),
                ct.ContentionProbes(admit=illegal),
                profile=profile,
            )
        with pytest.raises(ct.FloorViolation, match="FLOOR_BROKEN"):
            ct.audit_section_5_2_floor(profile, illegal, ct.gpu_requests_for())

    def test_gpu_absent_is_a_normal_profile_not_a_failure(self):
        profile = ct.profile_by_name("gpu_absent")
        assert profile.name in ct.NORMAL_PROFILES
        assert ct.GPU_ABSENT_IS_NORMAL_PROFILE is True
        audit = ct.audit_section_5_2_floor(profile, admit_at(profile), ct.gpu_requests_for())
        assert audit.gpu_admitted == 0
        assert audit.authority_refusals == (), "an absent card is not a permission problem"
        matrix = build_matrix(profile)
        # the rows that never asked for a card run normally on this normal profile
        for row in ("desktop", "voice"):
            assert matrix.cell(row, "admission").verdict == ct.PASS
        # the rows that cannot run without one are refused for capacity, explicitly
        for row in ("ide", "tournament"):
            cell = matrix.cell(row, "admission")
            assert cell.verdict == ct.FAIL
            assert "TELEMETRY_MISSING" in cell.reason
            assert matrix.admissions[row].failure_class == "capacity"
        assert matrix.physical_acceptance == ct.NOT_CHECKED

    def test_an_absent_card_reported_as_an_authority_denial_is_rejected(self):
        profile = ct.profile_by_name("gpu_absent")

        def wrong_class(request: AdmissionRequest) -> Admission:
            return Admission(
                state=AvailabilityState.DENIED, code="HZ_RESOURCE_GPU_AUTHORITY_ABSENT",
                reason="blamed the caller for having no card", placement=Placement.NONE,
                measured=True, request_digest=request.request_digest,
                failure_class=FAILURE_CLASS_AUTHORITY, decision=profile.host,
            )

        with pytest.raises(ct.FloorViolation, match="GPU_ABSENT_AS_AUTHORITY_FAILURE"):
            ct.build_contention_matrix(
                workloads_for(requests_for_profile()),
                ct.ContentionProbes(admit=wrong_class),
                profile=profile,
            )

    def test_gpu_full_profile_admits_every_row(self):
        matrix = build_matrix(ct.profile_by_name("gpu_full"))
        assert all(
            matrix.cell(row, "admission").verdict == ct.PASS for row in ct.CONTENTION_ROWS
        )
        # only the rows that asked for the card hold one
        assert matrix.gpu_admitted_rows() == ["ide", "tournament"]
        assert matrix.admissions["desktop"].placement is Placement.CPU

    def test_an_unmeasured_host_is_not_checked_for_every_cell(self):
        matrix = build_matrix(ct.profile_by_name("unmeasured"))
        counts = matrix.verdict_counts()
        assert counts[ct.NOT_CHECKED] == 12
        assert counts[ct.PASS] == 0

    def test_below_floor_is_false_for_an_unmeasured_record(self):
        assert ct.below_cpu_min_floor(HostMeasurement.absent()) is False


class TestHZ040ReceiptsAndDegradation:
    def test_receipts_pass_when_every_unit_reports_one_observed_receipt(self):
        good = {
            row: ct.ReceiptEvidence(
                dispatched=True, expected_units=1, instrument="work-store",
                rows=(make_receipt(task_id=f"hz040-{row}", action_id=f"a-{row}"),),
            )
            for row in ct.CONTENTION_ROWS
        }
        matrix = build_matrix(
            ct.profile_by_name("gpu_full"),
            receipts=lambda workload, admission: good[workload.row],
        )
        for row in ct.CONTENTION_ROWS:
            assert matrix.cell(row, "receipts").verdict == ct.PASS

    def test_a_dropped_unit_under_contention_is_a_fail(self):
        matrix = build_matrix(
            ct.profile_by_name("gpu_full"),
            receipts=lambda workload, admission: ct.ReceiptEvidence(
                dispatched=True, expected_units=2, instrument="work-store",
                rows=(make_receipt(task_id=workload.request.task_id),),
            ),
        )
        for row in ct.CONTENTION_ROWS:
            assert matrix.cell(row, "receipts").verdict == ct.FAIL
            assert "receipt(s) for 2 expected" in matrix.cell(row, "receipts").reason

    def test_an_uncertain_receipt_is_partial_never_pass(self):
        matrix = build_matrix(
            ct.profile_by_name("gpu_full"),
            receipts=lambda workload, admission: ct.ReceiptEvidence(
                dispatched=True, expected_units=1, instrument="work-store",
                rows=(make_receipt(
                    task_id=workload.request.task_id,
                    verification=VerificationOutcome.UNCERTAIN,
                    observation_refs=(), effect_state="undone",
                ),),
            ),
        )
        assert all(
            matrix.cell(row, "receipts").verdict == ct.PARTIAL for row in ct.CONTENTION_ROWS
        )

    def test_an_undispatched_row_is_not_checked(self):
        matrix = build_matrix(
            ct.profile_by_name("gpu_full"),
            receipts=lambda workload, admission: ct.ReceiptEvidence(
                dispatched=False, expected_units=1, instrument="work-store", rows=()
            ),
        )
        for row in ct.CONTENTION_ROWS:
            cell = matrix.cell(row, "receipts")
            assert cell.verdict == ct.NOT_CHECKED
            assert "never dispatched" in cell.reason

    def test_degradation_grades_against_the_rows_own_target(self):
        readings = {
            "desktop": ct.DegradationReading(True, 400, 500, 0, "latency-probe"),
            "ide": ct.DegradationReading(True, 700, 500, 0, "latency-probe"),
            "tournament": ct.DegradationReading(True, 4000, 500, 0, "latency-probe"),
            "voice": ct.DegradationReading(True, 100, 500, 3, "latency-probe"),
        }
        matrix = build_matrix(
            ct.profile_by_name("gpu_full"),
            degradation=lambda workload, admission: readings[workload.row],
        )
        assert matrix.cell("desktop", "degradation").verdict == ct.PASS
        assert matrix.cell("ide", "degradation").verdict == ct.PARTIAL
        assert matrix.cell("tournament", "degradation").verdict == ct.FAIL
        assert matrix.cell("voice", "degradation").verdict == ct.FAIL
        summary = matrix.column_summary()["degradation"]
        assert summary[ct.PASS] == 1 and summary[ct.PARTIAL] == 1 and summary[ct.FAIL] == 2

    def test_an_uninstrumented_reading_is_not_checked(self):
        matrix = build_matrix(
            ct.profile_by_name("gpu_full"),
            degradation=lambda workload, admission: ct.DegradationReading(
                False, 0, 500, 0, "no-instrument"
            ),
        )
        assert all(
            matrix.cell(row, "degradation").verdict == ct.NOT_CHECKED
            for row in ct.CONTENTION_ROWS
        )
        assert matrix.physical_acceptance == ct.NOT_CHECKED
        gate = ct.hz040_gate(matrix, [])
        assert gate["blank_cells"] == 0
        assert "no GPU" in gate["honesty_note"]

    def test_a_measured_host_is_the_only_way_to_claim_physical_acceptance(self):
        matrix = build_matrix(ct.profile_by_name("gpu_full"), evidence_kind="measured-host")
        assert matrix.physical_acceptance == ct.PASS


# ======================================================================================
# HZ-041 -- offline cold start
# ======================================================================================


def cold_cache() -> off.CacheStore:
    return off.CacheStore(
        [
            off.CachedSource(
                key="proposal", lane="cached_retrieval",
                payload=b"the approved proposal, cached",
                captured_at="2026-09-23T23:59:00+00:00", ttl_seconds=3600,
            ),
            off.CachedSource(
                key="old", lane="cached_retrieval", payload=b"stale copy",
                captured_at="2026-01-01T00:00:00+00:00", ttl_seconds=60,
            ),
            off.CachedSource(
                key="undated", lane="cached_retrieval", payload=b"no timestamp",
                captured_at=None,
            ),
        ]
    )


def offline_requests() -> list[off.ColdStartRequest]:
    rows = [
        off.ColdStartRequest(request_id=f"cloud-{lane}", lane=lane, payload=b"USER PAYLOAD " * 8)
        for lane in off.CLOUD_LANES
    ]
    rows += [
        off.ColdStartRequest(request_id="cache-hit", lane="cached_retrieval", cache_key="proposal"),
        off.ColdStartRequest(request_id="cache-stale", lane="cached_retrieval", cache_key="old"),
        off.ColdStartRequest(request_id="cache-undated", lane="cached_retrieval", cache_key="undated"),
        off.ColdStartRequest(request_id="cache-miss", lane="cached_retrieval", cache_key="absent-key"),
        off.ColdStartRequest(request_id="files", lane="registered_files"),
        off.ColdStartRequest(request_id="voice", lane="local_voice"),
        off.ColdStartRequest(request_id="model-unauthorized", lane="local_model",
                            payload=b"USER PAYLOAD " * 8),
    ]
    return rows


def run_offline(requests=None, **overrides):
    provider = overrides.pop("provider", None) or off.ProviderSpy(name="fake-provider")
    bundler = overrides.pop("bundler", None) or off.BundlerSpy(name="fake-bundler")
    report = off.run_offline_cold_start(
        requests or offline_requests(),
        cache=overrides.pop("cache", None) or cold_cache(),
        provider=provider,
        bundler=bundler,
        now=overrides.pop("now", FROZEN),
        **overrides,
    )
    return report, provider, bundler


class TestHZ041SocketLayer:
    def test_the_guard_blocks_every_route_and_records_it(self):
        with off.network_hard_disabled() as guard:
            for attempt in (
                lambda: socket.create_connection(("update.invalid", 443), timeout=0.01),
                lambda: socket.getaddrinfo("update.invalid", 443),
                lambda: socket.gethostbyname("update.invalid"),
                lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM).connect(
                    ("198.51.100.7", 443)
                ),
            ):
                with pytest.raises(off.NetworkHardDisabled):
                    attempt()
        assert guard.attempt_count == 4

    def test_the_guard_is_restored_after_the_block(self):
        original = socket.getaddrinfo
        with off.network_hard_disabled():
            assert socket.getaddrinfo is not original
        assert socket.getaddrinfo is original

    def test_the_guard_is_restored_after_a_failure_inside_the_block(self):
        original = socket.getaddrinfo
        with pytest.raises(RuntimeError):
            with off.network_hard_disabled():
                raise RuntimeError("the cold start blew up")
        assert socket.getaddrinfo is original

    def test_proving_the_guard_live_is_required_not_optional(self):
        with pytest.raises(off.OfflineContractViolation, match="proven live"):
            off.run_offline_cold_start(
                offline_requests(), cache=cold_cache(), provider=off.ProviderSpy(),
                bundler=off.BundlerSpy(), now=FROZEN, prove_the_guard=False,
            )

    def test_prove_guard_live_refuses_if_the_guard_let_it_through(self, monkeypatch):
        monkeypatch.setattr(socket, "create_connection", lambda *a, **k: object())
        with pytest.raises(off.OfflineContractViolation):
            off.prove_guard_live(off.SocketGuard())


class TestHZ041ExplicitLanes:
    def test_lane_codes_are_injective_and_every_lane_names_its_own(self):
        assert len(set(off.LANE_CODES)) == len(off.LANE_CODES)
        assert len(off.ALL_CODES) == len(set(off.ALL_CODES)), "a reused code hides two faults"
        for lane in off.OFFLINE_LANES:
            assert lane.code.startswith("HZ_OFFLINE_")

    def test_a_cloud_lane_cannot_be_declared_without_a_network_transport(self):
        with pytest.raises(ValueError):
            off.LaneSpec("x", "cloud", "local", "HZ_OFFLINE_X", "offline.x")

    def test_every_cloud_lane_is_explicit_with_its_own_code(self):
        report, _provider, _bundler = run_offline()
        seen = {row.lane: row for row in report.outcomes if row.lane in off.CLOUD_LANES}
        assert sorted(seen) == sorted(off.CLOUD_LANES)
        for lane, row in seen.items():
            assert row.served is False
            assert row.state == AvailabilityState.UNAVAILABLE.value
            assert row.code == off.LANE_BY_NAME[lane].code
            assert row.fault is not None
            assert row.fault.code == off.LANE_BY_NAME[lane].code
            assert row.fault.state.value in NON_SUCCESS_STATES
            assert row.fault.safe_to_retry is False
        assert len({row.code for row in seen.values()}) == len(off.CLOUD_LANES)

    def test_a_served_answer_may_never_carry_a_non_success_state(self):
        with pytest.raises(off.OfflineContractViolation, match="§13"):
            off.LaneOutcome(
                request_id="lie", lane="cloud_model",
                code="HZ_OFFLINE_CLOUD_MODEL_UNAVAILABLE",
                state=AvailabilityState.UNAVAILABLE.value, served=True, provenance="cloud",
                fault=None, payload_bytes_released_to_bundler=0,
                payload_bytes_released_to_provider=0, source_digest=None, detail="claim",
            )

    def test_an_unserved_row_must_name_a_fault(self):
        with pytest.raises(off.OfflineContractViolation, match="must be explicit"):
            off.LaneOutcome(
                request_id="quiet", lane="cloud_model",
                code="HZ_OFFLINE_CLOUD_MODEL_UNAVAILABLE",
                state=AvailabilityState.UNAVAILABLE.value, served=False, provenance="",
                fault=None, payload_bytes_released_to_bundler=0,
                payload_bytes_released_to_provider=0, source_digest=None, detail="",
            )


class TestHZ041CachedSources:
    def test_cached_sources_are_served_offline(self):
        report, _provider, _bundler = run_offline()
        served = {
            row.request_id
            for row in report.outcomes
            if row.lane == "cached_retrieval" and row.served
        }
        assert served == {"cache-hit", "cache-stale", "cache-undated"}
        fresh = next(row for row in report.outcomes if row.request_id == "cache-hit")
        assert fresh.state == AvailabilityState.AVAILABLE.value
        assert fresh.provenance == "cache"
        assert fresh.source_digest.startswith("sha256:")

    def test_a_stale_or_undated_hit_is_degraded_with_its_own_code(self):
        report, _provider, _bundler = run_offline()
        for request_id in ("cache-stale", "cache-undated"):
            row = next(r for r in report.outcomes if r.request_id == request_id)
            assert row.state == AvailabilityState.DEGRADED.value
            assert row.code == off.CACHE_STALE_CODE
            assert row.served is True

    def test_a_cache_miss_is_a_refusal_and_never_a_fetch(self):
        report, provider, bundler = run_offline()
        miss = next(r for r in report.outcomes if r.request_id == "cache-miss")
        assert miss.served is False
        assert miss.state == AvailabilityState.UNAVAILABLE.value
        assert miss.code == off.CACHE_MISS_CODE
        assert provider.call_count == 0
        assert bundler.payload_bytes == 0

    def test_local_lanes_keep_working_offline(self):
        report, provider, _bundler = run_offline()
        for request_id in ("files", "voice"):
            row = next(r for r in report.outcomes if r.request_id == request_id)
            assert row.served is True
            assert row.state == AvailabilityState.AVAILABLE.value
        assert provider.call_count == 0


class TestHZ041NoCloudFallback:
    def test_zero_provider_invocations_and_zero_payload_bytes(self):
        report, provider, bundler = run_offline()
        assert provider.call_count == 0
        assert provider.payload_bytes == 0
        assert bundler.payload_bytes == 0
        assert report.provider_call_count == 0
        assert report.provider_payload_bytes == 0
        assert report.bundler_payload_bytes == 0
        assert report.cloud_fallback_detected is False
        off.assert_zero_provider_contact(report)
        assert report.verdict == "PASS"

    def test_socket_was_touched_only_by_the_liveness_control(self):
        report, _provider, _bundler = run_offline()
        assert len(report.socket_attempts) == 1
        assert "update.invalid" in report.socket_attempts[0]

    def test_the_permitted_path_control_proves_the_spy_is_live(self):
        payload = b"PERMITTED PAYLOAD " * 7
        report, provider, bundler = run_offline(
            requests=[
                off.ColdStartRequest(
                    request_id="permitted", lane="local_model", payload=payload,
                    authorized=True, authority_id="auth-hz041",
                )
            ]
        )
        row = next(r for r in report.outcomes if r.request_id == "permitted")
        assert row.served is True
        assert provider.call_count == 1
        assert provider.payload_bytes == len(payload)
        assert bundler.payload_bytes == len(payload)
        assert row.payload_bytes_released_to_bundler == len(payload)
        assert row.payload_bytes_released_to_provider == len(payload)
        assert report.provider_lanes() == ("local_model",)

    def test_an_authorization_refusal_releases_no_payload_bytes_anywhere(self):
        """The estate rule: zero invocations is not enough; zero bytes must also hold."""
        report, provider, bundler = run_offline()
        row = next(r for r in report.outcomes if r.request_id == "model-unauthorized")
        assert row.served is False
        assert row.state == AvailabilityState.DENIED.value
        assert row.code == off.AUTHORITY_ABSENT_CODE
        assert row.payload_bytes_released_to_bundler == 0
        assert row.payload_bytes_released_to_provider == 0
        assert row.leaked_payload is False
        assert provider.call_count == 0
        assert bundler.payload_bytes == 0, (
            "a payload that reached the bundler escaped even though no call was made"
        )

    def test_a_refusal_that_did_leak_would_be_caught(self):
        from li.hz.availability import CapabilityFault

        fault = CapabilityFault(
            state=AvailabilityState.DENIED, capability="hz.windows.offline.local_model",
            code=off.AUTHORITY_ABSENT_CODE, reason="fixture", owner="HEZ",
            next_action="authority.grant",
        )
        row = off.LaneOutcome(
            request_id="leak", lane="local_model", code=off.AUTHORITY_ABSENT_CODE,
            state=AvailabilityState.DENIED.value, served=False, provenance="",
            fault=fault, payload_bytes_released_to_bundler=17,
            payload_bytes_released_to_provider=0, source_digest=None, detail="leaked",
        )
        assert row.leaked_payload is True
        report = off.ColdStartReport(
            outcomes=(row,), cached_sources_served=(), unavailable_lanes=("local_model",),
            provider_call_count=0, provider_payload_bytes=0, provider_name="fp",
            bundler_payload_bytes=17, bundler_name="fb", socket_attempts=(),
            guard_proven_live_by="control", network_disabled=True,
            verdict="FAIL", violations=(off.PAYLOAD_LEAK_AFTER_REFUSAL + ":leak",),
            now=FROZEN,
        )
        with pytest.raises(off.OfflineContractViolation, match="PAYLOAD_RELEASED_AFTER_REFUSAL"):
            off.assert_no_cloud_fallback(report)

    def test_a_served_cloud_lane_would_be_caught(self):
        row = off.LaneOutcome(
            request_id="fallback", lane="cloud_model",
            code="HZ_OFFLINE_LOCAL_LANE_SERVED",
            state=AvailabilityState.AVAILABLE.value, served=True, provenance="cloud",
            fault=None, payload_bytes_released_to_bundler=0,
            payload_bytes_released_to_provider=0, source_digest=None, detail="escalated",
        )
        report = off.ColdStartReport(
            outcomes=(row,), cached_sources_served=(), unavailable_lanes=(),
            provider_call_count=0, provider_payload_bytes=0, provider_name="fp",
            bundler_payload_bytes=0, bundler_name="fb", socket_attempts=(),
            guard_proven_live_by="control", network_disabled=True,
            verdict="FAIL", violations=(off.CLOUD_FALLBACK_VIOLATION,), now=FROZEN,
        )
        assert report.cloud_fallback_detected is True
        with pytest.raises(off.OfflineContractViolation, match="CLOUD_FALLBACK"):
            off.assert_no_cloud_fallback(report)

    def test_a_report_cannot_claim_pass_with_violations(self):
        with pytest.raises(off.OfflineContractViolation, match="cannot carry violations"):
            off.ColdStartReport(
                outcomes=(), cached_sources_served=(), unavailable_lanes=(),
                provider_call_count=0, provider_payload_bytes=0, provider_name="fp",
                bundler_payload_bytes=0, bundler_name="fb", socket_attempts=(),
                guard_proven_live_by="control", network_disabled=True,
                verdict="PASS", violations=("x",), now=FROZEN,
            )

    def test_an_enabled_network_is_not_a_cold_start(self):
        with pytest.raises(off.OfflineContractViolation, match="hard-disabled"):
            off.ColdStartReport(
                outcomes=(), cached_sources_served=(), unavailable_lanes=(),
                provider_call_count=0, provider_payload_bytes=0, provider_name="fp",
                bundler_payload_bytes=0, bundler_name="fb", socket_attempts=(),
                guard_proven_live_by="control", network_disabled=False,
                verdict="PASS", violations=(), now=FROZEN,
            )

    def test_an_authorized_request_must_name_its_authority(self):
        with pytest.raises(ValueError, match="authority"):
            off.ColdStartRequest(request_id="x", lane="local_model", authorized=True)
        with pytest.raises(ValueError, match="unknown lane"):
            off.ColdStartRequest(request_id="x", lane="teleport")


# ======================================================================================
# HZ-042 -- rollback and recovery
# ======================================================================================

STATE_FILES = {
    "active_model_set.json": b'{"route":"farm/experimental:business_crew","version":1}',
    "client_settings.json": b'{"default_context":16384,"start_behavior":"restore"}',
    "conversations.sqlite3": b"sqlite-format-user-conversations-v1",
    "projects.json": b'{"projects":[{"id":"ccc-api"}]}',
    "projects.sqlite3": b"sqlite-format-projects-v1",
    "gateway.token": b"super-secret-token-never-restored",
    "file_operations/selected_root.json": b'{"root":"E:/docs"}',
    "rolling_context/session.json": b'{"turns":3}',
}
KNOWN_GOOD = {
    "main.py": b"print('known good main')",
    "renderer.js": b"// known good renderer",
    "app.asar": b"known-good-asar-bytes",
}
STAGED = {
    "main.py": b"print('staged main')",
    "renderer.js": b"// staged renderer",
    "app.asar": b"staged-asar-bytes-0123456789",
}


def make_attempt(tmp_path: Path, *, newer_writer: str | None = None):
    sandbox = rc.build_disposable_sandbox(
        tmp_path / "estate", state_files=STATE_FILES, component_bytes=KNOWN_GOOD
    )
    attempt = rc.begin_update(
        sandbox,
        known_good_components=KNOWN_GOOD,
        staged_components=STAGED,
        known_good_identity="li-196-known-good",
        staged_identity="li-197-staged",
    )
    if newer_writer is not None:
        from li.baseline.rollback import RollbackLedger

        for entry in attempt.manifest.components:
            ledger = RollbackLedger(Path(entry.journal))
            ledger.append(
                Path(entry.destination), actor=newer_writer,
                payload=b"newer record " + entry.component.encode(),
            )
    return attempt, sandbox


class TestHZ042StateModel:
    def test_the_model_matches_the_real_state_layout_entry_for_entry(self):
        real = sorted(entry.name for entry in (REPO_ROOT / "state").iterdir())
        assert real == sorted(spec.name for spec in rc.REAL_STATE_LAYOUT)
        assert len(rc.REAL_STATE_LAYOUT) == 13

    def test_no_state_entry_is_restored_by_an_application_rollback(self):
        assert all(spec.restored_by_update is False for spec in rc.REAL_STATE_LAYOUT)
        with pytest.raises(ValueError, match="never restored"):
            rc.StateEntrySpec("conversations.sqlite3", rc.USER_DATA, restored_by_update=True)
        with pytest.raises(ValueError, match="never restored"):
            rc.StateEntrySpec("gateway.token", rc.SECRET, restored_by_update=True)

    def test_the_classification_is_disjoint_and_covers_the_tree(self):
        buckets = rc.USER_DATA_NAMES | rc.SECRET_NAMES | rc.TRANSIENT_NAMES
        assert buckets == rc.STATE_ENTRY_NAMES
        assert not (rc.USER_DATA_NAMES & rc.TRANSIENT_NAMES)
        assert "gateway.token" in rc.SECRET_NAMES
        assert "conversations.sqlite3" in rc.USER_DATA_NAMES
        assert "projects.sqlite3-wal" in rc.TRANSIENT_NAMES

    def test_inventory_is_read_only_and_digest_bound(self, tmp_path):
        sandbox = rc.build_disposable_sandbox(tmp_path / "estate", state_files=STATE_FILES)
        before = rc.inventory_state(sandbox / "state")
        after = rc.inventory_state(sandbox / "state")
        assert before.digest_identical(after)
        assert before.inventory_digest == after.inventory_digest
        assert set(before.user_data_digest_map()) <= rc.USER_DATA_NAMES
        payload = (sandbox / "state" / "gateway.token").read_bytes()
        assert before.digest_map()["gateway.token"] == "sha256:" + hashlib.sha256(payload).hexdigest()

    def test_a_dirty_wal_means_the_store_is_not_quiescent(self, tmp_path):
        sandbox = rc.build_disposable_sandbox(tmp_path / "estate", state_files=STATE_FILES)
        assert rc.inventory_state(sandbox / "state").quiescent is True
        (sandbox / "state" / "conversations.sqlite3-wal").write_bytes(b"uncommitted frames")
        dirty = rc.inventory_state(sandbox / "state")
        assert dirty.quiescent is False
        assert "conversations.sqlite3-wal" in dirty.non_quiescent_sidecars

    def test_differences_names_add_remove_and_change(self, tmp_path):
        sandbox = rc.build_disposable_sandbox(tmp_path / "estate", state_files=STATE_FILES)
        before = rc.inventory_state(sandbox / "state")
        (sandbox / "state" / "client_settings.json").write_bytes(b'{"theme":"dark"}')
        (sandbox / "state" / "notes.json").write_bytes(b"new")
        after = rc.inventory_state(sandbox / "state")
        diff = before.differences(after)
        assert diff["changed"] == ("client_settings.json",)
        assert diff["added"] == ("notes.json",)
        assert diff["removed"] == ()


class TestHZ042Recovery:
    def test_interrupted_update_boots_the_known_good_and_keeps_user_data(self, tmp_path):
        attempt, sandbox = make_attempt(tmp_path)
        rc.mark_update_started_but_unpromoted(attempt)
        state = sandbox / "state"
        before = rc.inventory_state(state)
        outcome = rc.recover_to_known_good(attempt, state_root=state, now=FROZEN)
        assert outcome.verdict == "RECOVERED"
        assert sorted(outcome.restored_components) == sorted(KNOWN_GOOD)
        assert outcome.boot_before == "li-196-known-good"
        assert outcome.boot_after == "li-196-known-good"
        for name, payload in KNOWN_GOOD.items():
            assert (sandbox / "installed" / name).read_bytes() == payload
        assert outcome.user_data_preserved is True
        assert before.digest_identical(outcome.user_data_after)
        gate = rc.hz042_gate(outcome)
        assert gate["exit_status"] == 0
        assert gate["user_data_preserved_by_digest"] is True

    def test_newer_journal_records_refuse_instead_of_reverting_user_data(self, tmp_path):
        """The decisive proof: digest-identical before and after, and nothing moved."""
        attempt, sandbox = make_attempt(tmp_path, newer_writer="app-runtime")
        state = sandbox / "state"
        before = rc.inventory_state(state)
        component_before = {
            name: (sandbox / "installed" / name).read_bytes() for name in KNOWN_GOOD
        }
        assert rc.newer_journal_components(attempt) == tuple(sorted(KNOWN_GOOD))

        outcome = rc.recover_to_known_good(attempt, state_root=state, now=FROZEN)
        after = rc.inventory_state(state)

        assert outcome.verdict == "REFUSED"
        assert outcome.restored_components == ()
        assert outcome.refused_components == tuple(sorted(KNOWN_GOOD))
        assert outcome.faults, "a refusal must name itself"
        assert {fault.code for fault in outcome.faults} == {"HZ_ROLLBACK_NEWER_JOURNAL_ROW"}
        for row in outcome.rows:
            assert row.head_actor == "app-runtime"
            assert row.own_sequence is not None and row.head_sequence is not None
            assert row.own_sequence < row.head_sequence
        assert before.digest_identical(after) is True
        assert outcome.user_data_preserved is True
        assert before.differences(after) == {"added": (), "removed": (), "changed": ()}
        assert before.inventory_digest == after.inventory_digest
        assert {
            name: (sandbox / "installed" / name).read_bytes() for name in KNOWN_GOOD
        } == component_before, "a refusal must not write either"
        assert rc.read_boot_pointer(attempt) == outcome.boot_before == outcome.boot_after

    def test_the_journal_audit_names_the_blockers_before_any_write(self, tmp_path):
        attempt, _sandbox = make_attempt(tmp_path, newer_writer="app-runtime")
        assert rc.newer_journal_components(attempt) == tuple(sorted(KNOWN_GOOD))
        clean, _clean_sandbox = make_attempt(tmp_path / "clean")
        assert rc.newer_journal_components(clean) == ()

    def test_a_state_tree_is_never_a_write_target(self, tmp_path):
        with pytest.raises(rc.RecoveryRefused) as refused:
            rc.assert_disposable_root(tmp_path / "estate" / "state")
        assert refused.value.fault.code == rc.LIVE_STATE_CODE
        for segment in ("workspaces", "logs", "results"):
            with pytest.raises(rc.RecoveryRefused):
                rc.assert_disposable_root(tmp_path / segment)
        with pytest.raises(rc.RecoveryRefused):
            rc.assert_disposable_root(pk.INSTALLED_EXECUTABLE_PATH.rsplit("\\", 1)[0])

    def test_a_refused_recovery_may_not_move_the_boot_pointer(self, tmp_path):
        attempt, sandbox = make_attempt(tmp_path, newer_writer="app-runtime")
        outcome = rc.recover_to_known_good(attempt, state_root=sandbox / "state", now=FROZEN)
        with pytest.raises(ValueError, match="boot pointer"):
            rc.RecoveryOutcome(
                verdict=outcome.verdict, rows=outcome.rows, boot_before=outcome.boot_before,
                boot_after="li-197-staged", user_data_before=outcome.user_data_before,
                user_data_after=outcome.user_data_after,
                user_data_preserved=outcome.user_data_preserved, reason=outcome.reason,
                faults=outcome.faults,
            )

    def test_preserved_may_not_be_asserted_independently_of_the_digests(self, tmp_path):
        attempt, sandbox = make_attempt(tmp_path)
        outcome = rc.recover_to_known_good(attempt, state_root=sandbox / "state", now=FROZEN)
        (sandbox / "state" / "client_settings.json").write_bytes(b'{"theme":"dark"}')
        later = rc.inventory_state(sandbox / "state")
        with pytest.raises(ValueError, match="digest comparison"):
            rc.RecoveryOutcome(
                verdict="RECOVERED", rows=outcome.rows, boot_before=outcome.boot_before,
                boot_after=outcome.boot_after, user_data_before=outcome.user_data_before,
                user_data_after=later, user_data_preserved=True,
                reason="claiming preservation over a real difference", faults=(),
            )

    def test_a_completed_update_boots_the_staged_identity(self, tmp_path):
        attempt, _sandbox = make_attempt(tmp_path)
        rc.complete_update(attempt)
        decision = rc.decide_boot(attempt)
        assert decision.target == "staged"
        assert decision.identity == "li-197-staged"
        assert decision.boots is True

    def test_booting_is_by_record_and_bytes_not_by_file_presence(self, tmp_path):
        attempt, sandbox = make_attempt(tmp_path)
        rc.complete_update(attempt)
        (sandbox / "installed" / "main.py").write_bytes(b"half written")
        decision = rc.decide_boot(attempt)
        assert decision.target == "none"
        assert decision.boots is False
        assert decision.fault.code == rc.STAGED_BYTES_INCOMPLETE_CODE

    def test_a_boot_record_naming_nothing_known_is_a_hard_stop(self, tmp_path):
        attempt, _sandbox = make_attempt(tmp_path)
        rc.write_boot_pointer(attempt, "li-198-from-nowhere")
        decision = rc.decide_boot(attempt)
        assert decision.target == "none"
        assert "does not know" in decision.reason

    def test_recovery_reports_which_pair_of_sequences_blocked(self, tmp_path):
        attempt, sandbox = make_attempt(tmp_path, newer_writer="app-runtime")
        outcome = rc.recover_to_known_good(attempt, state_root=sandbox / "state", now=FROZEN)
        public = outcome.to_public_dict()
        first = public["rows"][0]
        assert first["journal_head_actor"] == "app-runtime"
        assert first["own_sequence"] == 2
        assert first["journal_head_sequence"] == 3
        assert public["user_data_differences"] == {"added": (), "removed": (), "changed": ()}

    def test_known_good_boot_composition_is_reportable(self, tmp_path):
        attempt, sandbox = make_attempt(tmp_path, newer_writer="app-runtime")
        record = rc.known_good_boot(attempt, state_root=sandbox / "state", now=FROZEN)
        assert record["recovery_verdict"] == "REFUSED"
        assert record["user_data_preserved"] is True
        assert record["boot"]["target"] in ("none", "known_good")

    def test_state_entry_names_are_single_segments(self):
        with pytest.raises(ValueError):
            rc.StateEntrySpec("../escape", rc.USER_DATA)


# ======================================================================================
# HZ-043 -- factory boundary
# ======================================================================================


@pytest.fixture()
def bridge_map():
    return fy.inspect_factory_bridge()


class TestHZ043BridgeMap:
    def test_the_map_names_the_real_file_and_its_size(self, bridge_map):
        assert bridge_map.relpath == "li/factory_adapter.py"
        assert Path(bridge_map.path).is_file()
        assert bridge_map.line_count > 400

    def test_the_entry_point_map_gives_real_file_lines(self, bridge_map):
        lines = bridge_map.entry_point_map()
        assert len(lines) == len(fy.EXPECTED_ENTRY_POINTS)
        source_lines = Path(bridge_map.path).read_text(encoding="utf-8").splitlines()
        for symbol in bridge_map.entry_points():
            text = source_lines[symbol.line - 1]
            assert text.strip().startswith(f"def {symbol.name}("), (
                f"{bridge_map.relpath}:{symbol.line} is not {symbol.name}'s definition: {text!r}"
            )

    def test_the_file_line_map_covers_every_definition(self, bridge_map):
        mapping = bridge_map.file_line_map()
        assert any(line.endswith(" FactoryAdapter") for line in mapping)
        source_lines = Path(bridge_map.path).read_text(encoding="utf-8").splitlines()
        for line in mapping:
            path_part, rest = line.split(":", 1)
            number = int(rest.split()[0])
            assert path_part == bridge_map.relpath
            assert source_lines[number - 1].strip()

    def test_the_refusal_gate_is_located_and_its_call_sites_counted(self, bridge_map):
        assert any(
            name.split(".")[-1] == fy.REFUSAL_GATE for name in bridge_map.refusal_gate_lines
        )
        assert {"FactoryAdapter.prepare()", "FactoryAdapter.dispatch()",
                "FactoryAdapter.observe()"} <= set(bridge_map.called_from)
        source_lines = Path(bridge_map.path).read_text(encoding="utf-8").splitlines()
        for key, hits in bridge_map.called_from.items():
            for line_number in hits:
                assert fy.REFUSAL_GATE in source_lines[line_number - 1], key

    def test_the_bridge_state_artefacts_are_named_by_the_map(self, bridge_map):
        assert sorted(bridge_map.state_artefacts) == sorted(fy.BRIDGE_STATE_ARTEFACTS)

    def test_the_real_bridge_refuses_every_entry_point_today(self):
        """``BLOCKED_SAFE`` as a measured fact, checked without constructing anything."""
        from li.factory_adapter import FactoryAdapter, FactoryAdapterUnsupported

        with pytest.raises(FactoryAdapterUnsupported):
            FactoryAdapter._require_supported()

    def test_the_map_is_stable_for_the_same_source(self, bridge_map):
        again = fy.inspect_factory_bridge()
        assert again.source_sha256 == bridge_map.source_sha256
        assert again.file_line_map() == bridge_map.file_line_map()


class TestHZ043NoParallelQueue:
    def test_no_module_in_the_lane_defines_a_queue_or_scheduler(self):
        proof = fy.assert_no_parallel_queue()
        assert proof.no_parallel_queue is True, proof.violations
        for name in ("__init__.py", "packaged.py", "contention.py", "offline.py",
                     "recovery.py", "factory.py"):
            assert name in proof.modules
        for forbidden in ("Queue", "Scheduler", "Worker", "Deque", "Executor"):
            assert forbidden not in proof.classes

    def test_the_lane_imports_only_the_standard_library_and_li(self):
        directory = REPO_ROOT / "li" / "windows_lane"
        allowed_stdlib = {
            "__future__", "ast", "collections", "contextlib", "dataclasses", "datetime",
            "enum", "hashlib", "json", "os", "pathlib", "re", "socket", "textwrap", "typing",
        }
        for path in sorted(directory.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    roots = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        continue
                    roots = [(node.module or "").split(".")[0]]
                else:
                    continue
                for root in roots:
                    assert root in allowed_stdlib | {"li"}, f"{path.name} imports {root}"

    def test_the_lane_never_launches_or_measures_hardware(self):
        """AST-level: no process spawn, no device probe, anywhere in the lane."""
        directory = REPO_ROOT / "li" / "windows_lane"
        spawn_names = {
            "Popen", "check_output", "check_call", "system", "execv", "execve",
            "execvp", "spawnl", "kill", "killpg", "terminate", "waitpid",
        }
        for path in sorted(directory.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Attribute):
                        assert node.func.attr not in spawn_names, f"{path.name}:{node.lineno}"
                    if isinstance(node.func, ast.Name):
                        assert node.func.id not in {"__import__", "eval", "exec", "compile"}
                        assert node.func.id not in spawn_names
                elif isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])
            for banned_module in ("subprocess", "ctypes", "serial"):
                assert banned_module not in imported, f"{path.name} imports {banned_module}"

    def test_the_wrapper_delegates_and_exposes_no_enqueue(self):
        evidence = fy.delegation_evidence()
        assert evidence["forwarded_once_each"] is True
        assert evidence["results_are_delegate_objects"] is True
        assert evidence["call_count"] == 4
        public = set(evidence["wrapper_evidence"]["exposed_methods"])
        assert public == set(fy.EXPECTED_ENTRY_POINTS) | {"evidence"}
        for forbidden in ("enqueue", "schedule", "claim", "submit", "run_queue", "start_worker"):
            assert forbidden not in public

    def test_the_wrapper_refuses_to_build_an_adapter(self):
        with pytest.raises(ValueError, match="state root"):
            fy.WindowsFactoryBridge(None)

    def test_the_wrapper_refuses_a_partial_delegate(self):
        class _OnlyPrepare:
            def prepare(self, task):
                return {}

        with pytest.raises(ValueError, match="lacks"):
            fy.WindowsFactoryBridge(_OnlyPrepare())

    def test_the_wrapper_has_no_side_door(self):
        class _Stub:
            def prepare(self, task):
                return "d"

            def dispatch(self, draft):
                return "o"

            def observe(self, task_id, *, cancel_requested=False):
                return "v"

            def execute(self, task):
                return "e"

        bridge = fy.WindowsFactoryBridge(_Stub())
        with pytest.raises(AttributeError, match="not part of the reused"):
            bridge._delegate("enqueue", 1)
        assert bridge.call_count == 0

    def test_the_reused_surface_actually_exists(self, bridge_map):
        lines = fy.assert_bridge_surface_reused(bridge_map)
        assert len(lines) == len(fy.EXPECTED_ENTRY_POINTS)
        assert all(line.startswith("li/factory_adapter.py:") for line in lines)

    def test_claiming_reuse_of_a_missing_entry_point_is_refused(self, bridge_map):
        trimmed = fy.BridgeMap(
            path=bridge_map.path, relpath=bridge_map.relpath,
            line_count=bridge_map.line_count,
            symbols=tuple(
                symbol for symbol in bridge_map.symbols
                if not (symbol.kind == "method" and symbol.name == "observe")
            ),
            refusal_gate_lines=bridge_map.refusal_gate_lines,
            called_from=bridge_map.called_from,
            state_artefacts=bridge_map.state_artefacts,
            source_sha256=bridge_map.source_sha256,
        )
        with pytest.raises(fy.FactoryBoundaryViolation, match="does not define"):
            fy.assert_bridge_surface_reused(trimmed)

    def test_a_wrapper_that_grew_a_method_is_not_a_wrapper(self, bridge_map):
        class _Extra(fy.WindowsFactoryBridge):
            def enqueue(self, task):
                return self._delegate("prepare", task)

        with pytest.raises(fy.FactoryBoundaryViolation, match="enqueue"):
            fy.assert_bridge_surface_reused(bridge_map, wrapper=_Extra)

    def test_gate_reports_the_boundary_as_data(self, bridge_map):
        proof = fy.assert_no_parallel_queue()
        lines = fy.assert_bridge_surface_reused(bridge_map)
        delegation = fy.delegation_evidence()
        gate = fy.hz043_gate(bridge_map, proof, lines, delegation)
        assert gate["no_parallel_queue"] is True
        assert gate["parallel_queue_violations"] == []
        assert gate["exit_status"] == 0
        assert "BLOCKED_SAFE" in gate["honesty_note"]
        assert len(gate["entry_point_map"]) == len(fy.EXPECTED_ENTRY_POINTS)


# ======================================================================================
# cross-lane honesty
# ======================================================================================


def test_all_five_requirements_are_addressed_and_verifiable():
    parity = pk.build_parity_report(
        dev_identity=dev_identity(),
        installed_identity=pk.declared_installed_identity(),
        dev_surfaces=pk.collect_dev_tree_surfaces(),
    )
    matrix = build_matrix(ct.profile_by_name("cpu_min"))
    offline_report, _provider, _bundler = run_offline()
    proof = fy.assert_no_parallel_queue()
    assert parity.overall == pk.NOT_CHECKED
    assert matrix.physical_acceptance == ct.NOT_CHECKED
    assert offline_report.verdict == "PASS"
    assert proof.no_parallel_queue is True


def test_gate_exit_statuses_are_the_honest_ones(no_network):
    parity = pk.build_parity_report(
        dev_identity=dev_identity(),
        installed_identity=pk.declared_installed_identity(),
        dev_surfaces=pk.collect_dev_tree_surfaces(),
    )
    assert pk.hz039_gate(parity)["exit_status"] == 1
    matrix = build_matrix(ct.profile_by_name("gpu_full"))
    assert ct.hz040_gate(matrix, [])["exit_status"] == 1, (
        "uninstructed receipt and degradation columns cannot exit green"
    )
    assert fy.hz043_gate(
        fy.inspect_factory_bridge(),
        fy.assert_no_parallel_queue(),
        fy.assert_bridge_surface_reused(fy.inspect_factory_bridge()),
        fy.delegation_evidence(),
    )["exit_status"] == 0
