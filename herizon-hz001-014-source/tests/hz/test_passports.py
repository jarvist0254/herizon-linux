"""HZ-055 (hardware + CPU passports), HZ-069 (compatibility routes), HZ-053 (lineage).

The controls that matter in this file are the *negative* ones: an absent device that
cannot be promoted, a detected-but-untested route that cannot become PASS, and a
"Pure Herizon" record that names a custom kernel and is therefore refused.  Everything
is built from records the test itself seeds — no machine is observed, no file outside
``tmp_path`` is touched, and no socket is opened.
"""
from __future__ import annotations

import dataclasses

import pytest

from li.passports.compatibility import (
    BANNED_CLAIM_PHRASES,
    LIMIT_DIMENSIONS,
    ROUTE_CATALOG,
    ROUTE_ORDER,
    ROUTE_REQUIRES_DEVICE,
    ROUTE_UNIVERSAL_CLAIMS,
    ClaimRefused,
    Route,
    RouteLimits,
    RouteMeasurement,
    RouteObservation,
    assess_compatibility,
    build_compatibility_matrix,
    compatibility_claim,
    missing_dimensions,
    parse_route,
)
from li.passports.distro import (
    CUSTOM_KERNEL_LINEAGES,
    DECLARED_FIELDS,
    KERNEL_LINEAGES,
    MAINTENANCE_STATES,
    UPSTREAM_KERNEL_LINEAGES,
    DistroLineage,
    LineageClaimRefused,
    base_selection_status,
    kernel_originality_phrases,
    lineage_from_mapping,
    lineage_passport,
)
from li.passports.hardware import (
    DEVICE_KINDS,
    NON_SUCCESS_STATES,
    PASSPORT_STATES,
    PASSPORT_SUBJECT_KINDS,
    PROMOTION_DEVICE_ABSENT,
    PROMOTION_NOT_MEASURED,
    SUCCESS_STATES,
    TONE_NOT_CHECKED,
    TONE_OK,
    CpuFeatureObservation,
    DeviceIdentity,
    Measurement,
    Passport,
    PassportState,
    PromotionRefused,
    RenderedPassport,
    cpu_specialization_passport,
    is_inferential_method,
    not_checked_passport,
    parse_passport_state,
    promote,
    render_passport,
    validate_measurement_for,
)

TS = "2026-09-24T00:00:00+00:00"
LATER = "2026-09-25T09:30:00+00:00"

MIC_ID = "pci-0000:01:00.1"
OTHER_MIC_ID = "usb-audio-2"


# --------------------------------------------------------------------- fixtures/helpers


def present_device(device_id: str = MIC_ID, kind: str = "audio_input") -> DeviceIdentity:
    return DeviceIdentity(
        device_id=device_id,
        kind=kind,
        present=True,
        method="pactl list sources short",
        vendor="Example Audio",
        model="Array 3",
        observed_at=TS,
    )


def absent_device(device_id: str = MIC_ID, kind: str = "audio_input") -> DeviceIdentity:
    """The seeded absent device every promotion test starts from."""
    return DeviceIdentity(device_id=device_id, kind=kind, present=False, method=kind + " enum")


def measured(
    device: DeviceIdentity | None = None,
    *,
    method: str = "record 10 s and measure the input RMS floor",
    evidence: tuple[str, ...] = ("evidence/mic-rms.log",),
    unmet: tuple[str, ...] = (),
    notes: str = "",
    measured_at: str = LATER,
) -> Measurement:
    return Measurement(
        method=method,
        evidence_refs=evidence,
        measured_at=measured_at,
        verifier="HEZ",
        device=device,
        unmet=unmet,
        notes=notes,
    )


def device_passport(state: PassportState, device: DeviceIdentity) -> Passport:
    """A microphone passport in ``state``, carrying the given device observation."""
    if state is PassportState.NOT_CHECKED:
        return not_checked_passport(
            "microphone array", missing=["push-to-talk capture"], device=device
        )
    unmet = () if state is PassportState.PASS else ("level meter never exceeded the floor",)
    return Passport(
        subject="microphone array",
        state=state,
        requires_device=True,
        measurement=measured(
            device if device.present else None,
            unmet=unmet,
            notes="" if state is not PassportState.FAIL else "no capture device answered",
        ),
        device=device,
    )


def plain(state: PassportState) -> Passport:
    """A passport in ``state`` with no device dependency (for state-machine tests)."""
    if state is PassportState.NOT_CHECKED:
        return not_checked_passport("tiling compositor", missing=["keys-1..9 walkthrough"])
    return Passport(
        subject="tiling compositor",
        state=state,
        measurement=measured(
            unmet=() if state is PassportState.PASS else ("snap-to-edge missed",),
            notes="window manager refused the resize" if state is PassportState.FAIL else "",
        ),
    )


ALL_STATES = (
    PassportState.PASS,
    PassportState.PARTIAL,
    PassportState.FAIL,
    PassportState.NOT_CHECKED,
)


# ===================================================================== HZ-055: the states


class TestPassportStateSet:
    def test_state_set_is_exactly_the_four_declared_values(self) -> None:
        assert PASSPORT_STATES == {"PASS", "PARTIAL", "FAIL", "NOT_CHECKED"}
        assert set(member.value for member in PassportState) == PASSPORT_STATES

    def test_only_pass_is_a_success_state(self) -> None:
        assert SUCCESS_STATES == {"PASS"}
        assert NON_SUCCESS_STATES == {"PARTIAL", "FAIL", "NOT_CHECKED"}

    @pytest.mark.parametrize(
        "raw",
        ["OK", "ok", "SKIPPED", "skipped", "N/A", "ASSUMED", "", "supported", None, 123, [], True, False],
    )
    def test_any_fifth_word_is_refused(self, raw: object) -> None:
        with pytest.raises(ValueError):
            parse_passport_state(raw)

    @pytest.mark.parametrize("raw", ["  ", "n/a", "-", "unknown", "pending"])
    def test_a_state_may_not_be_a_placeholder_either(self, raw: str) -> None:
        with pytest.raises(ValueError):
            parse_passport_state(raw)

    @pytest.mark.parametrize("raw", ["PASS", "pass", " Not_Checked ", "FAIL"])
    def test_the_four_values_parse_onto_the_enum(self, raw: str) -> None:
        assert parse_passport_state(raw).value.strip().upper() == raw.strip().upper()

    def test_a_bool_is_never_read_as_pass(self) -> None:
        with pytest.raises(ValueError):
            parse_passport_state(True)


class TestNoTruthyCoercion:
    """The structural rule: NOT_CHECKED cannot reach a caller as "true"."""

    @pytest.mark.parametrize("state", ALL_STATES)
    def test_a_passport_has_no_truth_value_at_all(self, state: PassportState) -> None:
        passport = plain(state)
        with pytest.raises(TypeError):
            bool(passport)
        with pytest.raises(TypeError):
            if passport:  # pragma: no cover - the raise is the assertion
                pass

    @pytest.mark.parametrize(
        "state",
        [PassportState.PASS, PassportState.PARTIAL, PassportState.FAIL, PassportState.NOT_CHECKED],
    )
    def test_passes_is_true_for_pass_only(self, state: PassportState) -> None:
        assert plain(state).passes is (state is PassportState.PASS)

    @pytest.mark.parametrize(
        "name",
        ["is_ok", "state_is_ok", "ok", "success", "is_success", "supported", "passed", "healthy", "usable"],
    )
    def test_no_soft_success_helper_exists(self, name: str) -> None:
        assert not hasattr(Passport, name), f"a {name}() helper is a truthy coercion path"

    @pytest.mark.parametrize("state", [PassportState.PARTIAL, PassportState.FAIL, PassportState.NOT_CHECKED])
    def test_public_payload_reports_success_false(self, state: PassportState) -> None:
        payload = plain(state).to_public_dict()
        assert payload["success"] is False
        assert payload["state"] == state.value

    def test_public_payload_reports_success_for_pass(self) -> None:
        payload = plain(PassportState.PASS).to_public_dict()
        assert payload["success"] is True
        assert payload["state"] == "PASS"

    def test_renderer_marks_only_pass_ok(self) -> None:
        for state in ALL_STATES:
            rendered = render_passport(plain(state))
            assert rendered.ok is (state is PassportState.PASS)
            assert rendered.state == state.value
            assert state.value in rendered.text
        assert render_passport(plain(PassportState.PASS)).tone == TONE_OK
        assert render_passport(plain(PassportState.NOT_CHECKED)).tone == TONE_NOT_CHECKED

    def test_renderer_cannot_be_built_with_ok_for_a_non_pass_state(self) -> None:
        with pytest.raises(ValueError):
            RenderedPassport(text="x: NOT_CHECKED", tone=TONE_OK, ok=True, state="NOT_CHECKED")
        with pytest.raises(ValueError):
            RenderedPassport(text="x", tone="ok", ok=False, state="PASS")
        with pytest.raises(ValueError):
            RenderedPassport(text="x", tone="probably", ok=False, state="PARTIAL")


class TestConstructionRefusals:
    def test_pass_without_a_measurement_is_refused(self) -> None:
        with pytest.raises(ValueError):
            Passport(subject="gpu", state="PASS")

    def test_not_checked_without_a_reason_is_refused(self) -> None:
        with pytest.raises(ValueError):
            Passport(subject="gpu", state="NOT_CHECKED")

    def test_not_checked_may_not_hide_a_measurement(self) -> None:
        with pytest.raises(ValueError):
            Passport(
                subject="gpu",
                state="NOT_CHECKED",
                reason="nothing was checked",
                measurement=measured(present_device()),
            )

    def test_partial_without_an_unmet_requirement_is_refused(self) -> None:
        with pytest.raises(ValueError):
            Passport(subject="gpu", state="PARTIAL", measurement=measured(present_device()))

    def test_fail_without_a_stated_cause_is_refused(self) -> None:
        with pytest.raises(ValueError):
            Passport(subject="gpu", state="FAIL", measurement=measured(present_device()))

    @pytest.mark.parametrize(
        "method",
        [
            "inferred from the installed package",
            "assumed because upstream lists it",
            "expected to work",
            "guessed",
        ],
    )
    def test_a_measurement_may_not_be_an_inference(self, method: str) -> None:
        with pytest.raises(ValueError):
            Measurement(
                method=method,
                evidence_refs=("e/1",),
                measured_at=TS,
                verifier="HEZ",
            )
        assert is_inferential_method(method)

    def test_a_measurement_needs_evidence_and_a_signatory(self) -> None:
        with pytest.raises(ValueError):
            Measurement(method="rms floor", evidence_refs=(), measured_at=TS, verifier="HEZ")
        with pytest.raises(ValueError):
            Measurement(method="rms floor", evidence_refs=("e/1",), measured_at="yesterday", verifier="HEZ")
        with pytest.raises(ValueError):
            Measurement(method="rms floor", evidence_refs=("e/1",), measured_at=TS, verifier="  ")

    def test_subject_kind_must_be_declared(self) -> None:
        with pytest.raises(ValueError):
            Passport(subject="x", state="NOT_CHECKED", reason="nothing", subject_kind="vibes")
        assert "hardware" in PASSPORT_SUBJECT_KINDS

    def test_device_identity_must_say_how_presence_was_observed(self) -> None:
        with pytest.raises(ValueError):
            DeviceIdentity(device_id="mic-1", kind="audio_input", present=True)
        with pytest.raises(ValueError):
            DeviceIdentity(device_id="mic-1", kind="microphone", present=True, method="x", observed_at=TS)
        assert "present" in {field.name for field in dataclasses.fields(DeviceIdentity)}

    def test_a_present_device_cannot_be_un_timestamped(self) -> None:
        with pytest.raises(ValueError):
            DeviceIdentity(device_id="mic-1", kind="audio_input", present=True, method="pactl")

    def test_absent_device_needs_no_method_but_still_names_the_device(self) -> None:
        device = DeviceIdentity(device_id="mic-1", kind="audio_input", present=False)
        assert device.observed is False
        assert DEVICE_KINDS


class TestAbsentDeviceNeverPasses:
    def test_an_absent_device_record_is_not_checked(self) -> None:
        passport = device_passport(PassportState.NOT_CHECKED, absent_device())
        assert passport.state is PassportState.NOT_CHECKED
        assert passport.required_device_absent is True
        assert passport.passes is False
        assert "absent" in passport.reason
        assert "missing measurement" in passport.reason

    def test_building_a_pass_over_an_absent_device_is_refused(self) -> None:
        with pytest.raises(ValueError):
            Passport(
                subject="microphone array",
                state="PASS",
                requires_device=True,
                measurement=measured(absent_device()),
                device=absent_device(),
            )

    @pytest.mark.parametrize(
        "measurement_device",
        [
            None,
            absent_device(),
            present_device(device_id=OTHER_MIC_ID),
        ],
        ids=["no device in the measurement", "still absent", "a different present device"],
    )
    def test_a_seeded_absent_device_cannot_be_promoted(
        self, measurement_device: DeviceIdentity | None
    ) -> None:
        passport = device_passport(PassportState.NOT_CHECKED, absent_device())
        with pytest.raises(PromotionRefused) as excinfo:
            promote(passport, "PASS", measured(measurement_device))
        assert excinfo.value.code == PROMOTION_DEVICE_ABSENT
        assert passport.state is PassportState.NOT_CHECKED  # unchanged, not mutated

    def test_the_refusal_is_visible_through_the_pure_predicate_too(self) -> None:
        passport = device_passport(PassportState.NOT_CHECKED, absent_device())
        assert validate_measurement_for(passport, measured(present_device(device_id=OTHER_MIC_ID))) == (
            PROMOTION_DEVICE_ABSENT
        )
        assert validate_measurement_for(passport, measured(absent_device())) == PROMOTION_DEVICE_ABSENT

    def test_an_absent_record_is_not_reopened_by_an_inferential_method(self) -> None:
        passport = device_passport(PassportState.NOT_CHECKED, absent_device())
        with pytest.raises((PromotionRefused, ValueError)):
            promote(
                passport,
                "PASS",
                Measurement(
                    method="inferred from the kernel module being loaded",
                    evidence_refs=("e/1",),
                    measured_at=LATER,
                    verifier="HEZ",
                    device=present_device(),
                ),
            )

    def test_the_only_way_to_pass_is_a_new_record_from_a_present_device(self) -> None:
        seeded = device_passport(PassportState.NOT_CHECKED, absent_device())
        rechecked = device_passport(PassportState.PASS, present_device())
        assert seeded.passes is False
        assert rechecked.passes is True
        assert rechecked.device is not None and rechecked.device.present

    def test_pass_must_be_measured_on_the_device_it_names(self) -> None:
        device = present_device()
        with pytest.raises(ValueError):
            Passport(
                subject="microphone array",
                state="PASS",
                requires_device=True,
                measurement=measured(present_device(device_id=OTHER_MIC_ID)),
                device=device,
            )

    def test_promoting_to_not_checked_is_not_a_thing(self) -> None:
        passport = device_passport(PassportState.NOT_CHECKED, absent_device())
        with pytest.raises(PromotionRefused):
            promote(passport, "NOT_CHECKED", measured(present_device()))

    def test_partials_still_need_their_unmet_requirement_named(self) -> None:
        passport = plain(PassportState.NOT_CHECKED)
        with pytest.raises(PromotionRefused) as excinfo:
            promote(passport, "PARTIAL", measured(present_device()))
        assert excinfo.value.code == PROMOTION_NOT_MEASURED
        assert passport.state is PassportState.NOT_CHECKED


class TestCpuSpecialization:
    def observation(self, *, declared: bool, usable: bool) -> CpuFeatureObservation:
        return CpuFeatureObservation(
            feature="avx512f",
            declared_by_cpu=declared,
            usable_by_this_build=usable,
            method="cpuid read plus a compiled-in dispatch probe",
            observed_at=TS,
        )

    def test_nothing_observed_is_not_checked(self) -> None:
        passport = cpu_specialization_passport("avx512f")
        assert passport.state is PassportState.NOT_CHECKED
        assert "cpu feature observation" in passport.reason

    def test_a_feature_bit_is_not_a_measured_specialization(self) -> None:
        passport = cpu_specialization_passport("avx512f", self.observation(declared=True, usable=True))
        assert passport.state is PassportState.NOT_CHECKED
        assert "benchmark" in passport.reason

    def test_a_measurement_without_a_recorded_verdict_is_not_checked(self) -> None:
        passport = cpu_specialization_passport(
            "avx512f",
            self.observation(declared=True, usable=True),
            measured(present_device(kind="cpu"), method="int8 throughput comparison"),
        )
        assert passport.state is PassportState.NOT_CHECKED
        assert "verdict" in passport.reason

    def test_a_pass_needs_bit_verdict_and_a_device_naming_measurement(self) -> None:
        observation = self.observation(declared=True, usable=True)
        on_cpu = DeviceIdentity(
            device_id="cpu-0", kind="cpu", present=True, method="lscpu", observed_at=TS
        )
        passport = cpu_specialization_passport(
            "avx512f",
            observation,
            measured(on_cpu, method="int8 throughput comparison against the avx2 path"),
            "PASS",
        )
        assert passport.state is PassportState.PASS
        assert passport.passes is True

    def test_a_bit_the_build_cannot_use_never_passes(self) -> None:
        observation = self.observation(declared=True, usable=False)
        passport = cpu_specialization_passport(
            "avx512f", observation, measured(present_device(kind="cpu")), "PASS"
        )
        assert passport.state is PassportState.NOT_CHECKED
        assert "usable by this build" in passport.reason

    def test_an_observation_of_a_positive_bit_must_name_its_method(self) -> None:
        with pytest.raises(ValueError):
            CpuFeatureObservation(feature="avx2", declared_by_cpu=True, usable_by_this_build=True)


# ===================================================================== HZ-069: the routes


def route_measured(
    route: Route,
    *,
    outcomes: dict[str, PassportState] | None = None,
    device: DeviceIdentity | None = None,
    unmet: str = "",
    scope: str = "",
) -> list[RouteMeasurement]:
    verdicts = outcomes or {}
    default_device = device if device is not None else present_device(kind="gpu")
    records: list[RouteMeasurement] = []
    for dimension in LIMIT_DIMENSIONS:
        outcome = verdicts.get(dimension, PassportState.PASS)
        records.append(
            RouteMeasurement(
                dimension=dimension,
                outcome=outcome,
                measurement=measured(
                    default_device,
                    method=f"{dimension} measured on {route.value}",
                    evidence=(f"evidence/{route.value}/{dimension}.log",),
                    unmet=(unmet,) if (outcome is not PassportState.PASS and unmet) else (),
                    notes=scope,
                ),
            )
        )
    return records


class TestRouteCatalog:
    def test_one_entry_per_declared_route(self) -> None:
        assert set(ROUTE_CATALOG) == set(ROUTE_ORDER)
        assert [route.value for route in ROUTE_ORDER] == [
            "native",
            "sandboxed",
            "web",
            "wine_proton",
            "bounded_vm",
            "remote",
        ]

    @pytest.mark.parametrize("route", ROUTE_ORDER)
    def test_every_route_declares_all_five_limit_dimensions(self, route: Route) -> None:
        limits = ROUTE_CATALOG[route]
        assert isinstance(limits, RouteLimits)
        statements = limits.as_dimension_statements()
        assert len(statements) == len(LIMIT_DIMENSIONS) == 5
        for dimension in LIMIT_DIMENSIONS:
            assert limits.dimension(dimension).strip()

    def test_a_route_missing_a_limit_statement_cannot_be_declared(self) -> None:
        with pytest.raises(ValueError):
            RouteLimits(fidelity="x", device_access="y", offline="", performance="z", security="w")

    def test_limits_are_readonly(self) -> None:
        with pytest.raises(TypeError):
            ROUTE_CATALOG[Route.NATIVE] = RouteLimits("a", "b", "c", "d", "e")  # type: ignore[index]

    def test_parse_route_normalizes_names(self) -> None:
        assert parse_route("proton") is Route.WINE_PROTON
        assert parse_route("flatpak") is Route.SANDBOXED
        assert parse_route("pwa") is Route.WEB
        assert parse_route("remote-windows") is Route.REMOTE
        with pytest.raises(ValueError):
            parse_route("wine-and-everything")


class TestNeverInferSupportFromAvailability:
    @pytest.mark.parametrize("route", ROUTE_ORDER)
    def test_a_present_route_is_still_not_checked(self, route: Route) -> None:
        observation = RouteObservation(
            route=route,
            present=True,
            how="command -v probe",
            implementation="some-runtime",
            version="9.0",
            observed_at=TS,
        )
        passport = assess_compatibility(route, observation)
        assert passport.state is PassportState.NOT_CHECKED
        assert passport.passes is False

    def test_detected_but_untested_installation_names_the_missing_measurement(self) -> None:
        observation = RouteObservation(
            route=Route.WINE_PROTON,
            present=True,
            how="command -v wine",
            implementation="wine",
            version="9.0",
            observed_at=TS,
            device=present_device(kind="gpu"),
        )
        passport = assess_compatibility(Route.WINE_PROTON, observation)
        assert passport.state is PassportState.NOT_CHECKED
        assert "missing measurement" in passport.reason
        for dimension in LIMIT_DIMENSIONS:
            assert f"{dimension} on the wine_proton route" in passport.reason
        assert "availability is not support" in passport.reason
        assert "wine 9.0" in passport.reason

    def test_the_matrix_with_no_input_is_six_not_checked_records(self) -> None:
        matrix = build_compatibility_matrix()
        assert len(matrix) == len(ROUTE_ORDER)
        assert {passport.state for passport in matrix} == {PassportState.NOT_CHECKED}
        assert all("missing measurement" in passport.reason for passport in matrix)

    def test_the_matrix_with_only_observations_is_still_all_not_checked(self) -> None:
        observations = [
            RouteObservation(route=route, present=True, how="dpkg -l", observed_at=TS)
            for route in ROUTE_ORDER
        ]
        matrix = build_compatibility_matrix(observations)
        assert all(passport.state is PassportState.NOT_CHECKED for passport in matrix)
        assert sum(1 for passport in matrix if passport.passes) == 0

    def test_four_of_five_dimensions_measured_is_still_not_checked(self) -> None:
        records = route_measured(Route.NATIVE)[:-1]
        passport = assess_compatibility(Route.NATIVE, None, records)
        assert passport.state is PassportState.NOT_CHECKED
        assert "security on the native route" in passport.reason
        assert missing_dimensions(records) == ("security",)

    def test_a_present_but_unmeasured_device_route_cannot_pass(self) -> None:
        records = route_measured(Route.WINE_PROTON, device=None)
        without_device = [
            dataclasses.replace(
                record,
                measurement=dataclasses.replace(record.measurement, device=None),
            )
            for record in records
        ]
        assert ROUTE_REQUIRES_DEVICE[Route.WINE_PROTON] is True
        passport = assess_compatibility(Route.WINE_PROTON, None, without_device)
        assert passport.state is PassportState.NOT_CHECKED
        assert "device" in passport.reason


class TestRouteVerdicts:
    def test_all_five_dimensions_pass_gives_a_passport(self) -> None:
        passport = assess_compatibility(
            Route.NATIVE,
            RouteObservation(route=Route.NATIVE, present=True, how="dpkg -l gimp", observed_at=TS),
            route_measured(Route.NATIVE, scope="gimp 2.10 opens and saves .xcf"),
        )
        assert passport.state is PassportState.PASS
        assert passport.passes is True
        assert len(passport.limits) == 5

    def test_a_partial_dimension_makes_the_route_partial_not_pass(self) -> None:
        passport = assess_compatibility(
            Route.SANDBOXED,
            None,
            route_measured(
                Route.SANDBOXED,
                outcomes={"device_access": PassportState.PARTIAL},
                unmet="usb passthrough not granted by the manifest",
                scope="org.chatapp.Chat v5",
            ),
        )
        assert passport.state is PassportState.PARTIAL
        assert passport.passes is False
        assert "usb passthrough" in passport.blocker

    def test_a_failed_dimension_makes_the_route_fail(self) -> None:
        passport = assess_compatibility(
            Route.WINE_PROTON,
            None,
            route_measured(
                Route.WINE_PROTON,
                outcomes={"fidelity": PassportState.FAIL},
                unmet="the title's anti-cheat client refuses to start",
                scope="title-a",
                device=present_device(kind="gpu"),
            ),
        )
        assert passport.state is PassportState.FAIL
        assert "anti-cheat" in passport.blocker

    def test_observation_and_route_must_agree(self) -> None:
        with pytest.raises(ValueError):
            assess_compatibility(
                Route.WEB,
                RouteObservation(route=Route.NATIVE, present=True, how="dpkg", observed_at=TS),
            )

    def test_a_present_observation_must_say_how(self) -> None:
        with pytest.raises(ValueError):
            RouteObservation(route=Route.WEB, present=True)

    def test_an_absent_device_may_not_back_a_route_measurement(self) -> None:
        records = route_measured(Route.WINE_PROTON, device=absent_device(kind="gpu"))
        with pytest.raises(ValueError):
            assess_compatibility(Route.WINE_PROTON, None, records)

    def test_a_route_measurement_cannot_record_not_checked(self) -> None:
        with pytest.raises(ValueError):
            RouteMeasurement(
                dimension="fidelity",
                outcome=PassportState.NOT_CHECKED,
                measurement=measured(present_device()),
            )


class TestRouteSpecificLimits:
    def test_the_remote_route_can_never_claim_offline_support(self) -> None:
        records = route_measured(Route.REMOTE)
        with pytest.raises(ValueError):
            assess_compatibility(Route.REMOTE, None, records)

    def test_the_web_route_can_never_claim_local_device_support(self) -> None:
        records = route_measured(Route.WEB, outcomes={"device_access": PassportState.PASS})
        with pytest.raises(ValueError):
            assess_compatibility(Route.WEB, None, records)

    def test_the_web_route_offline_may_record_a_negative_result(self) -> None:
        passport = assess_compatibility(
            Route.WEB,
            None,
            route_measured(
                Route.WEB,
                outcomes={"offline": PassportState.FAIL, "device_access": PassportState.PARTIAL},
                unmet="no service worker cache; the app is blank without network",
                scope="the provider's web app",
            ),
        )
        assert passport.state is PassportState.FAIL
        assert passport.passes is False


class TestClaims:
    def test_a_pass_claim_names_its_measured_scope_and_limits(self) -> None:
        passport = assess_compatibility(
            Route.NATIVE,
            None,
            route_measured(Route.NATIVE, scope="gimp 2.10"),
        )
        claim = compatibility_claim(passport, "gimp 2.10 opens and saves .xcf offline")
        assert "gimp 2.10" in claim
        for dimension in LIMIT_DIMENSIONS:
            assert f"{dimension}:" in claim, "a claim must carry the declared limit of every dimension"

    @pytest.mark.parametrize(
        "phrase",
        [
            "Proton means universal gaming on Herizon",
            "every game works out of the box",
            "full commercial app support via the web route",
        ],
    )
    def test_universal_claims_are_refused(self, phrase: str) -> None:
        passport = assess_compatibility(Route.NATIVE, None, route_measured(Route.NATIVE, scope="gimp"))
        with pytest.raises(ClaimRefused) as excinfo:
            compatibility_claim(passport, phrase)
        assert excinfo.value.code == "HZ_CLAIM_UNIVERSAL"

    def test_banned_phrases_cover_the_marketing_claim_too(self) -> None:
        assert any("distro" in phrase for phrase in BANNED_CLAIM_PHRASES)
        assert "universal gaming" in BANNED_CLAIM_PHRASES

    def test_a_not_checked_route_offers_no_claim_at_all(self) -> None:
        passport = assess_compatibility(Route.WINE_PROTON, None)
        with pytest.raises(ClaimRefused) as excinfo:
            compatibility_claim(passport, "some title runs")
        assert excinfo.value.code == "HZ_CLAIM_NOT_PASSED"

    def test_every_route_records_the_claim_it_forbids(self) -> None:
        assert set(ROUTE_UNIVERSAL_CLAIMS) == set(ROUTE_ORDER)
        assert "Proton" in ROUTE_UNIVERSAL_CLAIMS[Route.WINE_PROTON]

    def test_a_claim_must_name_a_scope(self) -> None:
        passport = assess_compatibility(Route.NATIVE, None, route_measured(Route.NATIVE, scope="gimp"))
        with pytest.raises(ClaimRefused):
            compatibility_claim(passport, "   ")


# ===================================================================== HZ-053: lineage


BASE_FIELDS: dict[str, object] = {
    "base_distro": "Debian",
    "base_release": "12",
    "kernel_version": "6.1.0-21",
    "kernel_source_project": "kernel.org",
    "upstream_project": "debian",
    "upstream_release": "bookworm",
    "maintenance_state": "unknown",
    "linux_foundation_statement": (
        "Herizon OS is built on Debian 12 and ships the Linux kernel Debian ships."
    ),
    "declared_by": "HEZ",
    "declared_at": TS,
}

PURE_SURFACE = (
    "product identity",
    "user session",
    "desktop experience",
    "AI control plane",
    "action and evidence contracts",
    "updates",
    "recovery",
)


def lineage(**changes: object) -> DistroLineage:
    fields = dict(BASE_FIELDS)
    fields.update(
        {
            "kernel_lineage": "distribution_kernel",
            "pure_herizon": True,
            "herizon_surface": PURE_SURFACE,
            "license_obligations": ("GPLv2 source offer for the kernel", "Debian notices"),
        }
    )
    fields.update(changes)
    return DistroLineage(**fields)  # type: ignore[arg-type]


class TestDeclaredLineage:
    def test_the_lineage_is_data(self) -> None:
        record = lineage()
        assert record.base_distro == "Debian"
        assert record.kernel_lineage in KERNEL_LINEAGES
        assert record.upstream_project == "debian"
        assert record.pure_herizon is True
        assert record.is_upstream_kernel is True

    def test_declared_dict_round_trips_through_the_strict_parser(self) -> None:
        record = lineage()
        payload = record.to_declared_dict()
        payload.pop("lineage_id")  # derived, so a re-parsed record must not declare it
        reparsed = lineage_from_mapping(
            {
                **payload,
                "pure_herizon": record.pure_herizon,
                "herizon_surface": record.herizon_surface,
                "license_obligations": record.license_obligations,
                "notes": record.notes,
                "evidence_refs": record.evidence_refs,
            }
        )
        assert reparsed.lineage_id == record.lineage_id

    def test_the_lineage_id_is_content_derived(self) -> None:
        assert lineage().lineage_id == lineage(declared_at=LATER).lineage_id
        assert lineage().lineage_id != lineage(kernel_version="6.12.4").lineage_id

    def test_an_undeclared_kernel_lineage_is_refused(self) -> None:
        with pytest.raises(ValueError):
            lineage(kernel_lineage="whatever the base gives us")

    def test_lineage_fields_must_be_declared_not_defaulted(self) -> None:
        for name in DECLARED_FIELDS:
            with pytest.raises(ValueError):
                lineage(**{name: ""})

    def test_a_mapping_with_a_missing_field_is_refused(self) -> None:
        payload = lineage().to_declared_dict()
        del payload["upstream_project"]
        with pytest.raises(ValueError):
            lineage_from_mapping(payload)

    def test_a_mapping_with_an_unknown_field_is_refused(self) -> None:
        payload = lineage().to_declared_dict()
        payload["kernel_is_herizon_own"] = True
        with pytest.raises(ValueError):
            lineage_from_mapping(payload)

    def test_maintenance_states_are_a_closed_set(self) -> None:
        assert "unknown" in MAINTENANCE_STATES
        with pytest.raises(ValueError):
            lineage(maintenance_state="definitely maintained forever")


class TestPureHerizonIsNotAKernelClaim:
    @pytest.mark.parametrize("custom", sorted(CUSTOM_KERNEL_LINEAGES))
    def test_claiming_pure_herizon_over_a_custom_kernel_is_refused(self, custom: str) -> None:
        with pytest.raises(LineageClaimRefused) as excinfo:
            lineage(kernel_lineage=custom)
        assert excinfo.value.code == "HZ_LINEAGE_CUSTOM_KERNEL"
        assert "defer" in excinfo.value.reason.lower()

    @pytest.mark.parametrize("upstream", sorted(UPSTREAM_KERNEL_LINEAGES))
    def test_every_upstream_lineage_may_declare_the_original_experience(self, upstream: str) -> None:
        record = lineage(kernel_lineage=upstream)
        assert record.pure_herizon is True and record.is_upstream_kernel is True

    def test_the_claim_must_be_tied_to_the_declared_foundation(self) -> None:
        with pytest.raises(LineageClaimRefused) as excinfo:
            lineage(linux_foundation_statement="This is the original Herizon experience.")
        assert excinfo.value.code == "HZ_LINEAGE_FOUNDATION_UNNAMED"

    def test_the_claim_must_name_what_herizon_actually_owns(self) -> None:
        with pytest.raises(LineageClaimRefused) as excinfo:
            lineage(herizon_surface=())
        assert excinfo.value.code == "HZ_LINEAGE_SURFACE_UNDECLARED"

    def test_the_claim_must_carry_its_license_obligations(self) -> None:
        with pytest.raises(LineageClaimRefused):
            lineage(license_obligations=())

    @pytest.mark.parametrize(
        "statement",
        [
            "Debian 12 userspace running our own kernel.",
            "The Herizon kernel replaces the upstream one.",
            "A Linux distribution with a kernel written from scratch.",
        ],
    )
    def test_kernel_originality_copy_is_refused(self, statement: str) -> None:
        with pytest.raises(LineageClaimRefused):
            lineage(linux_foundation_statement=statement, pure_herizon=False)
        assert kernel_originality_phrases(statement)

    def test_a_non_pure_record_may_still_declare_a_custom_kernel(self) -> None:
        record = lineage(pure_herizon=False, kernel_lineage="custom")
        assert record.kernel_lineage == "custom"
        assert record.pure_herizon is False
        assert "custom" in record.public_statement()

    def test_the_public_statement_names_the_foundation(self) -> None:
        statement = lineage().public_statement()
        assert "Debian 12" in statement
        assert "distribution_kernel" in statement
        assert "original system experience" in statement


class TestMaintainedClaim:
    def test_a_maintained_state_needs_evidence(self) -> None:
        with pytest.raises(LineageClaimRefused) as excinfo:
            lineage(maintenance_state="actively_maintained")
        assert excinfo.value.code == "HZ_LINEAGE_MAINTENANCE_UNEVIDENCED"

    def test_actively_maintained_needs_an_end_of_support_date(self) -> None:
        with pytest.raises(LineageClaimRefused):
            lineage(
                maintenance_state="actively_maintained",
                maintenance_evidence=("evidence/upstream-eol-page",),
            )

    def test_the_maintained_passport_is_not_checked_without_a_measurement(self) -> None:
        record = lineage(
            maintenance_state="actively_maintained",
            maintenance_evidence=("evidence/upstream-eol-page",),
            upstream_end_of_support="2028-06-01T00:00:00+00:00",
        )
        passport = lineage_passport(record)
        assert passport.state is PassportState.NOT_CHECKED
        assert "HZ-044" in passport.reason
        assert passport.passes is False

    def test_the_maintained_passport_passes_only_with_a_measurement(self) -> None:
        record = lineage(
            maintenance_state="actively_maintained",
            maintenance_evidence=("evidence/upstream-eol-page",),
            upstream_end_of_support="2028-06-01T00:00:00+00:00",
        )
        passport = lineage_passport(
            record,
            Measurement(
                method="two-week maintainer comparison of build, update and recovery paths",
                evidence_refs=("docs/verification/2026-09-24-hz044-comparison.md",),
                measured_at=LATER,
                verifier="HEZ",
            ),
        )
        assert passport.state is PassportState.PASS

    def test_base_selection_is_recorded_as_undecided(self) -> None:
        passport = base_selection_status()
        assert passport.state is PassportState.NOT_CHECKED
        assert "HZ-044" in passport.reason
        assert passport.passes is False


# --------------------------------------------------------------------- lane hygiene


def test_lane_stays_offline_and_side_effect_free(no_network: bool, tmp_path) -> None:
    """No passport, route or lineage call in this file touches the network or the repo."""
    assert no_network is True
    matrix = build_compatibility_matrix()
    assert len(matrix) == 6
    assert list(tmp_path.iterdir()) == []
