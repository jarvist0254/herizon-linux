"""HZ-056 — accessibility modes: declared state, and no voice required.

Three properties are asserted here because the requirement turns on them:

* a mode is **declared**, never inferred — the API has no theme input at all, and an
  unknown field is refused by name;
* a text-only task plan **completes with voice disabled and every mode on**;
* screen-reader behaviour is ``NOT_CHECKED`` on this machine (no assistive technology is
  installed here) and the code offers no path that marks it PASS without one.
"""
from __future__ import annotations

import dataclasses

import pytest

from li.access.modes import (
    ACCESSIBILITY_MODES,
    AT_REQUIRED_FOR_PASS,
    CHANNELS,
    DECLARED_BY,
    SETTING_FIELDS,
    TEXT_ONLY_CHANNELS,
    VOICE_CHANNELS,
    AccessibilityGap,
    AccessibilitySetting,
    AssistiveTechInventory,
    AssistiveTechObservation,
    Mode,
    ModeSupport,
    TaskOutcome,
    TaskStep,
    TextOnlyPlan,
    complete_text_only_plan,
    mode_support,
    parse_mode,
    setting_from_mapping,
    settings_from_declarations,
    text_only_plan,
)
from li.passports.hardware import (
    Measurement,
    Passport,
    PassportState,
)

TS = "2026-09-24T00:00:00+00:00"
LATER = "2026-09-25T09:30:00+00:00"


def declaration(mode: Mode, *, enabled: bool = True, declared_by: str = "operator") -> dict[str, object]:
    return {
        "mode": mode.value,
        "enabled": enabled,
        "declared_by": declared_by,
        "declared_at": TS,
    }


def setting(mode: Mode, *, enabled: bool = True, declared_by: str = "operator") -> AccessibilitySetting:
    return setting_from_mapping(declaration(mode, enabled=enabled, declared_by=declared_by))


def all_modes_on() -> tuple[AccessibilitySetting, ...]:
    return tuple(setting(mode) for mode in ACCESSIBILITY_MODES)


#: The state of this build host: nobody has enumerated assistive technology.
NO_AT = AssistiveTechInventory()


def screen_reader_present() -> AssistiveTechInventory:
    return AssistiveTechInventory(
        entries=(
            AssistiveTechObservation(
                product="screen-reader-a",
                connected=True,
                method="at-spi registry query over the session bus",
                observed_at=TS,
                evidence_refs=("evidence/at-spi-list",),
            ),
        ),
        checked=True,
        method="at-spi registry query over the session bus",
        observed_at=TS,
    )


def qualified(method: str = "walk every shipped screen and announce each label") -> Measurement:
    return Measurement(
        method=method,
        evidence_refs=("evidence/access-walkthrough.log",),
        measured_at=LATER,
        verifier="HEZ",
    )


def step(step_id: str = "open", **kw: object) -> TaskStep:
    fields: dict[str, object] = {
        "instruction": "Press Enter to open the recovery console",
        "label": "recovery console",
        "channels": ("text", "keyboard"),
    }
    fields.update(kw)
    return TaskStep(step_id=step_id, **fields)  # type: ignore[arg-type]


def recovery_plan() -> TextOnlyPlan:
    return text_only_plan(
        "roll the last update back from text mode",
        (
            step("s1", instruction="Press Enter to open the recovery console", label="recovery console"),
            step("s2", instruction="Type the snapshot name", label="snapshot name"),
            step("s3", instruction="Read the confirmation line and press Y", label="confirmation"),
        ),
    )


# ------------------------------------------------------------------ declared, not inferred


class TestModesAreDeclared:
    def test_the_five_modes_are_the_ones_the_spec_names(self) -> None:
        assert [mode.value for mode in ACCESSIBILITY_MODES] == [
            "keyboard_only",
            "screen_reader",
            "high_contrast",
            "reduced_motion",
            "text_only",
        ]

    def test_a_setting_record_has_no_appearance_input(self) -> None:
        names = {field.name for field in dataclasses.fields(AccessibilitySetting)}
        assert names == set(SETTING_FIELDS)
        for sneaky in ("theme", "palette", "prefers_color_scheme", "style", "inferred_from"):
            assert sneaky not in names

    @pytest.mark.parametrize(
        "raw",
        [
            {"mode": "high_contrast", "enabled": True, "declared_by": "operator", "declared_at": TS, "theme": "dark"},
            {"mode": "reduced_motion", "enabled": True, "declared_by": "operator", "declared_at": TS, "prefers_color_scheme": "dark"},
            {"mode": "high_contrast", "enabled": True, "declared_by": "operator", "declared_at": TS, "gtk_theme": "ClassicHighContrast"},
        ],
    )
    def test_an_appearance_field_is_refused_by_name(self, raw: dict[str, object]) -> None:
        with pytest.raises(ValueError) as excinfo:
            setting_from_mapping(raw)
        offending = sorted(set(raw) - SETTING_FIELDS)[0]
        assert offending in str(excinfo.value)

    @pytest.mark.parametrize("who", ["inferred", "from_theme", "theme", "system", "", "  "])
    def test_only_a_named_declarer_counts(self, who: str) -> None:
        with pytest.raises(ValueError):
            setting_from_mapping({"mode": "high_contrast", "enabled": True, "declared_by": who, "declared_at": TS})
        assert "inferred" not in DECLARED_BY

    def test_a_declaration_needs_a_timestamp(self) -> None:
        with pytest.raises(ValueError):
            AccessibilitySetting(mode=Mode.HIGH_CONTRAST, enabled=True, declared_by="operator", declared_at="")
        with pytest.raises(ValueError):
            AccessibilitySetting(mode=Mode.HIGH_CONTRAST, enabled="yes", declared_by="operator", declared_at=TS)

    def test_high_contrast_on_is_not_the_same_record_as_a_dark_theme(self) -> None:
        on = setting(Mode.HIGH_CONTRAST, enabled=True)
        off = setting(Mode.HIGH_CONTRAST, enabled=False)
        assert on.statement() != off.statement()
        assert on.enabled is True and off.enabled is False
        assert "operator" in on.statement()

    def test_reduced_motion_is_declared_per_declarer(self) -> None:
        recovery = setting(Mode.REDUCED_MOTION, declared_by="recovery_default")
        assert recovery.declared_by == "recovery_default"
        assert "recovery_default" in recovery.statement()

    def test_a_mode_declared_twice_is_refused(self) -> None:
        with pytest.raises(ValueError):
            settings_from_declarations([declaration(Mode.TEXT_ONLY), declaration(Mode.TEXT_ONLY)])

    def test_only_the_four_fields_are_accepted(self) -> None:
        with pytest.raises(ValueError):
            setting_from_mapping({"mode": "text_only", "enabled": True, "declared_by": "operator"})

    def test_parse_mode_normalizes_and_refused_the_rest(self) -> None:
        assert parse_mode("high-contrast") is Mode.HIGH_CONTRAST
        assert parse_mode("Screen Reader") is Mode.SCREEN_READER
        with pytest.raises(ValueError):
            parse_mode("reading_mode")


# --------------------------------------------------------------- support is a passport


class TestModeSupport:
    @pytest.mark.parametrize("mode", ACCESSIBILITY_MODES)
    def test_a_declared_mode_is_still_not_checked(self, mode: Mode) -> None:
        support = mode_support(setting(mode), None, NO_AT)
        assert support.passport.state is PassportState.NOT_CHECKED
        assert support.supported is False
        assert "missing measurement" in support.passport.reason

    def test_the_passport_state_machine_is_the_shared_one(self) -> None:
        support = mode_support(setting(Mode.TEXT_ONLY), None, NO_AT)
        assert isinstance(support.passport, Passport)
        assert support.passport.subject_kind == "accessibility_mode"

    def test_setting_and_passport_must_agree(self) -> None:
        with pytest.raises(ValueError):
            ModeSupport(
                mode=Mode.HIGH_CONTRAST,
                setting=setting(Mode.TEXT_ONLY),
                passport=mode_support(setting(Mode.HIGH_CONTRAST), None, NO_AT).passport,
            )

    def test_a_support_record_needs_an_accessibility_passport(self) -> None:
        with pytest.raises(ValueError):
            ModeSupport(
                mode=Mode.TEXT_ONLY,
                setting=setting(Mode.TEXT_ONLY),
                passport=Passport(subject="other", state=PassportState.NOT_CHECKED, reason="nothing"),
            )

    def test_a_measurement_without_a_verdict_is_not_checked(self) -> None:
        support = mode_support(setting(Mode.KEYBOARD_ONLY), qualified(), NO_AT)
        assert support.passport.state is PassportState.NOT_CHECKED
        assert "verdict" in support.passport.reason

    def test_a_recorded_verdict_promotes_a_non_at_mode(self) -> None:
        support = mode_support(setting(Mode.KEYBOARD_ONLY), qualified(), NO_AT, "PASS")
        assert support.passport.state is PassportState.PASS
        assert support.supported is True

    def test_a_partial_verdict_never_reads_as_support(self) -> None:
        support = mode_support(
            setting(Mode.KEYBOARD_ONLY),
            Measurement(
                method="keyboard walkthrough of every shipped screen",
                evidence_refs=("evidence/keyboard-walk.log",),
                measured_at=LATER,
                verifier="HEZ",
                unmet=("the file picker traps focus",),
            ),
            NO_AT,
            "PARTIAL",
        )
        assert support.passport.state is PassportState.PARTIAL
        assert support.supported is False


class TestScreenReaderCannotBeFaked:
    def test_no_assistive_technology_means_not_checked(self) -> None:
        support = mode_support(setting(Mode.SCREEN_READER), None, NO_AT)
        assert support.passport.state is PassportState.NOT_CHECKED
        assert AT_REQUIRED_FOR_PASS in support.passport.reason

    def test_a_measurement_and_a_pass_verdict_still_cannot_claim_it(self) -> None:
        support = mode_support(
            setting(Mode.SCREEN_READER), qualified(), NO_AT, "PASS"
        )
        assert support.passport.state is PassportState.NOT_CHECKED
        assert support.supported is False
        assert "false claim" in support.passport.reason

    def test_a_screen_reader_pass_verdict_over_an_empty_inventory_yields_not_checked(self) -> None:
        support = mode_support(
            setting(Mode.SCREEN_READER), qualified(), NO_AT, PassportState.PASS
        )
        assert support.passport.state is PassportState.NOT_CHECKED
        assert support.supported is False

    def test_an_unchecked_inventory_is_not_reported_as_absent(self) -> None:
        support = mode_support(setting(Mode.SCREEN_READER), None, AssistiveTechInventory())
        assert "no assistive-technology enumeration was performed" in support.passport.reason

    def test_a_claimed_absence_must_say_how_it_was_enumerated(self) -> None:
        with pytest.raises(ValueError):
            AssistiveTechInventory(checked=True)

    def test_a_connected_observation_needs_method_evidence_and_a_timestamp(self) -> None:
        with pytest.raises(ValueError):
            AssistiveTechObservation(product="screen-reader-a", connected=True)
        with pytest.raises(ValueError):
            AssistiveTechObservation(
                product="screen-reader-a", connected=True, method="at-spi query", observed_at=TS
            )

    def test_with_a_real_at_and_a_verdict_it_may_pass(self) -> None:
        inventory = screen_reader_present()
        support = mode_support(
            setting(Mode.SCREEN_READER),
            qualified("announced every label in screen-reader-a across the shipped screens"),
            inventory,
            "PASS",
        )
        assert support.passport.state is PassportState.PASS
        assert support.supported is True

    def test_the_rule_is_evidence_shaped_not_hardcoded(self) -> None:
        """A named AT that is *not connected* is still no evidence."""
        not_connected = AssistiveTechInventory(
            entries=(AssistiveTechObservation(product="screen-reader-a", connected=False),),
            checked=True,
            method="at-spi registry query",
            observed_at=TS,
        )
        support = mode_support(setting(Mode.SCREEN_READER), qualified(), not_connected, "PASS")
        assert support.passport.state is PassportState.NOT_CHECKED


# ----------------------------------------------------------- a step's declared demands


class TestStepDemands:
    def test_the_channel_set_is_closed(self) -> None:
        assert "voice" in CHANNELS and "audio" in CHANNELS
        assert VOICE_CHANNELS == frozenset({"voice", "audio"})
        assert TEXT_ONLY_CHANNELS == frozenset({"text", "keyboard"})
        with pytest.raises(ValueError):
            step("s", channels=("text", "haptic"))

    def test_a_voice_step_is_flagged_as_needing_voice(self) -> None:
        assert step("v", channels=("text", "voice")).needs_voice is True
        assert step("v", channels=("text",), voice_required=True).needs_voice is True
        assert step("v").needs_voice is False

    @pytest.mark.parametrize(
        "kw",
        [
            {"channels": ("text", "voice")},
            {"channels": ("audio", "text")},
            {"voice_required": True},
            {"channels": ("text", "keyboard"), "pointer_required": True},
            {"channels": ("text", "visual_indicator")},
        ],
    )
    def test_a_text_only_plan_cannot_be_built_from_such_a_step(self, kw: dict[str, object]) -> None:
        with pytest.raises(AccessibilityGap) as excinfo:
            text_only_plan("recover", (step("s1", **kw),))  # type: ignore[arg-type]
        assert excinfo.value.code == "HZ_ACCESS_VOICE_REQUIRED"
        assert excinfo.value.step_id == "s1"

    def test_a_text_only_plan_cannot_be_built_empty(self) -> None:
        with pytest.raises(ValueError):
            TextOnlyPlan(objective="nothing", steps=())

    def test_duplicate_step_ids_are_refused(self) -> None:
        with pytest.raises(ValueError):
            text_only_plan("recover", (step("s1"), step("s1")))

    def test_an_unlabelled_step_refuses_under_the_screen_reader(self) -> None:
        plan = text_only_plan("recover", (step("s1", label=""),))
        with pytest.raises(AccessibilityGap) as excinfo:
            complete_text_only_plan(plan, [setting(Mode.SCREEN_READER)])
        assert excinfo.value.mode == "screen_reader"
        assert "label" in excinfo.value.reason

    def test_a_pointer_step_refuses_under_keyboard_only(self) -> None:
        assert step("s", pointer_required=True).gaps_for(Mode.KEYBOARD_ONLY)
        assert step("s").gaps_for(Mode.KEYBOARD_ONLY) == ()

    def test_contrast_and_motion_are_separate_declared_facts(self) -> None:
        """A contrast-dependent step is refused by high contrast only — no theme, no
        inference from the motion setting, and no cross-mode leakage."""
        contrast = step("c", contrast_dependent=True)
        motion = step("m", animated=True)
        assert contrast.gaps_for(Mode.HIGH_CONTRAST)
        assert contrast.gaps_for(Mode.REDUCED_MOTION) == ()
        assert motion.gaps_for(Mode.REDUCED_MOTION)
        assert motion.gaps_for(Mode.HIGH_CONTRAST) == ()

    def test_a_contrast_dependent_step_refuses_the_high_contrast_mode(self) -> None:
        plan = text_only_plan("recover", (step("c", contrast_dependent=True),))
        with pytest.raises(AccessibilityGap) as excinfo:
            complete_text_only_plan(plan, [setting(Mode.HIGH_CONTRAST)])
        assert excinfo.value.mode == "high_contrast"

    def test_an_animated_step_refuses_reduced_motion(self) -> None:
        plan = text_only_plan("recover", (step("m", animated=True),))
        with pytest.raises(AccessibilityGap) as excinfo:
            complete_text_only_plan(plan, [setting(Mode.REDUCED_MOTION)])
        assert excinfo.value.mode == "reduced_motion"

    def test_a_disabled_mode_does_not_block_the_plan(self) -> None:
        plan = text_only_plan("recover", (step("c", contrast_dependent=True),))
        outcome = complete_text_only_plan(plan, [setting(Mode.HIGH_CONTRAST, enabled=False)])
        assert outcome.completed is True
        assert outcome.modes_active == ()


# ------------------------------------------------------------- no voice required (G8)


class TestNoVoiceRequired:
    def test_the_plan_completes_with_every_mode_on_and_voice_off(self) -> None:
        settings = all_modes_on()
        support = [mode_support(entry, None, NO_AT) for entry in settings]
        outcome = complete_text_only_plan(
            recovery_plan(), settings, voice_available=False, support=support
        )
        assert outcome.completed is True
        assert outcome.used_voice is False
        assert outcome.steps_completed == 3
        assert set(outcome.modes_active) == {mode.value for mode in ACCESSIBILITY_MODES}

    def test_it_also_completes_when_voice_is_available_but_unused(self) -> None:
        settings = all_modes_on()
        outcome = complete_text_only_plan(
            recovery_plan(), settings, voice_available=True
        )
        assert outcome.completed is True
        assert outcome.used_voice is False
        assert outcome.voice_available is True

    def test_running_the_plan_cannot_verify_the_screen_reader(self) -> None:
        settings = all_modes_on()
        support = [mode_support(entry, None, NO_AT) for entry in settings]
        outcome = complete_text_only_plan(
            recovery_plan(), settings, voice_available=False, support=support
        )
        assert outcome.completed is True
        assert outcome.screen_reader_verified is False
        assert outcome.support_for(Mode.SCREEN_READER).state is PassportState.NOT_CHECKED

    def test_an_outcome_that_used_voice_is_not_representable_as_complete(self) -> None:
        with pytest.raises(ValueError):
            TaskOutcome(
                plan_id="plan-1",
                completed=True,
                used_voice=True,
                voice_available=True,
                steps_completed=1,
                modes_active=(),
            )

    def test_a_completed_outcome_carrying_refusals_is_refused(self) -> None:
        with pytest.raises(ValueError):
            TaskOutcome(
                plan_id="plan-1",
                completed=True,
                used_voice=False,
                voice_available=False,
                steps_completed=1,
                modes_active=(),
                refusals=("screen_reader: s1 has no label",),
            )

    def test_support_for_an_undeclared_mode_is_refused(self) -> None:
        outcome = complete_text_only_plan(recovery_plan(), [])
        with pytest.raises(ValueError):
            outcome.support_for(Mode.SCREEN_READER)

    def test_the_runner_only_accepts_a_text_only_plan(self) -> None:
        with pytest.raises(ValueError):
            complete_text_only_plan("roll back from a terminal", [])

    def test_the_gap_carries_structure_not_just_prose(self) -> None:
        plan = text_only_plan("recover", (step("s1", label=""), step("s2", label="")))
        with pytest.raises(AccessibilityGap) as excinfo:
            complete_text_only_plan(plan, [setting(Mode.SCREEN_READER)])
        gap = excinfo.value
        assert gap.code == "HZ_ACCESS_MODE_GAP"
        assert gap.mode == "screen_reader"
        assert gap.step_id == "s1"
        assert "s2" in gap.reason


def test_the_access_lane_stays_offline_and_writes_nothing(no_network: bool, tmp_path) -> None:
    assert no_network is True
    outcome = complete_text_only_plan(recovery_plan(), all_modes_on())
    assert outcome.completed is True
    assert list(tmp_path.iterdir()) == []
