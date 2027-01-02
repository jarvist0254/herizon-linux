"""Accessibility modes — HZ-056 (LINUX_SPEC "Voice, multilingual and accessibility",
release gate 12 "installer-through-recovery accessibility").

*"Keyboard/screen-reader navigation, high contrast, reduced motion and text-only
recovery must work without speech or an avatar."*

Two invariants are structural here rather than documented:

1. **Declared, never inferred.**  Each :class:`AccessibilitySetting` carries
   ``declared_by`` (operator, product default, or recovery default) and ``declared_at``.
   There is no theme, palette or ``prefers-color-scheme`` input anywhere in this module,
   and :func:`setting_from_mapping` refuses an unknown key *by name* — so
   ``{"mode": "high_contrast", "theme": "dark"}`` cannot make a theme read as a
   declaration.  Per-step facts :attr:`TaskStep.contrast_dependent` and
   :attr:`TaskStep.animated` are declared the same way; nothing here looks at a theme to
   decide whether contrast or motion was asked for.
2. **No voice required.**  A :class:`TextOnlyPlan` cannot be *constructed* from a step
   that needs speech, hears audio, or depends on a pointer — there is no flag that lets
   one in.  :func:`complete_text_only_plan` then runs it under every enabled mode and
   reports ``used_voice=False``, whether or not voice was available at the time.

Support states reuse :class:`~li.passports.hardware.PassportState` so there is one
vocabulary for "does it work".  :func:`mode_support` returns ``NOT_CHECKED`` for
screen-reader behaviour unless an :class:`AssistiveTechObservation` names a connected AT
product *and* someone recorded a verdict — the honest state of a build host with no AT
installed.  Running a plan never upgrades that state: :class:`TaskOutcome` carries the
support records through unchanged, so completion cannot launder an unverified claim.

Stdlib only, no I/O: this module reads no settings file, no display, and no device.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Mapping, Optional, Sequence

from li.hz.values import parse_iso8601_utc, stable_id
from li.passports.hardware import (
    Measurement,
    Passport,
    PassportState,
    not_checked_passport,
    parse_passport_state,
)

__all__ = [
    "ACCESSIBILITY_MODES",
    "AT_REQUIRED_FOR_PASS",
    "CHANNELS",
    "DECLARED_BY",
    "SETTING_FIELDS",
    "TEXT_ONLY_CHANNELS",
    "VOICE_CHANNELS",
    "AccessibilityGap",
    "AccessibilitySetting",
    "AssistiveTechInventory",
    "AssistiveTechObservation",
    "Mode",
    "ModeSupport",
    "TaskOutcome",
    "TaskStep",
    "TextOnlyPlan",
    "complete_text_only_plan",
    "mode_support",
    "parse_mode",
    "setting_from_mapping",
    "settings_from_declarations",
    "text_only_plan",
]


class Mode(str, Enum):
    """The five modes HZ-056 names."""

    KEYBOARD_ONLY = "keyboard_only"
    SCREEN_READER = "screen_reader"
    HIGH_CONTRAST = "high_contrast"
    REDUCED_MOTION = "reduced_motion"
    TEXT_ONLY = "text_only"


ACCESSIBILITY_MODES: tuple[Mode, ...] = (
    Mode.KEYBOARD_ONLY,
    Mode.SCREEN_READER,
    Mode.HIGH_CONTRAST,
    Mode.REDUCED_MOTION,
    Mode.TEXT_ONLY,
)

#: What a step may require the user to perceive or act with.  ``voice`` and ``audio``
#: are the two a text-only plan must never need.
CHANNELS: tuple[str, ...] = ("text", "keyboard", "pointer", "visual_indicator", "audio", "voice")

#: The channels text-only recovery may rely on.
TEXT_ONLY_CHANNELS: frozenset[str] = frozenset({"text", "keyboard"})

#: Channels that make a step voice-dependent, which HZ-056 forbids.
VOICE_CHANNELS: frozenset[str] = frozenset({"voice", "audio"})

#: Who may declare a mode.  ``"inferred"`` is deliberately absent, and so is
#: ``"from_theme"``.
DECLARED_BY: tuple[str, ...] = ("operator", "product_default", "recovery_default")

#: The exact fields a setting record may carry.  Anything else is refused by name.
SETTING_FIELDS: frozenset[str] = frozenset({"mode", "enabled", "declared_by", "declared_at"})

#: The screen-reader rule: PASS needs a named AT product observed connected here.
AT_REQUIRED_FOR_PASS = "an assistive technology observed connected on this machine"


def parse_mode(value: object) -> Mode:
    """Strict mode parse onto :class:`Mode` (hyphens and case are normalized)."""
    if isinstance(value, Mode):
        return value
    if isinstance(value, str):
        text = value.strip().lower().replace("-", "_").replace(" ", "_")
        for member in Mode:
            if member.value == text:
                return member
    raise ValueError(f"mode must be one of {[m.value for m in Mode]}, got {value!r}")


def _flag(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a bool")
    return value


def _channel_tuple(value: object, name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, (tuple, list)):
        raise ValueError(f"{name} must be a sequence of channel names")
    items = tuple(str(item).strip().lower() for item in value)
    for item in items:
        if item not in CHANNELS:
            raise ValueError(f"{name} contains an undeclared channel {item!r}")
    return items


class AccessibilityGap(ValueError):
    """A mode requirement a plan or record cannot meet.

    Carries the mode and step so automation reads structure, not prose.
    """

    def __init__(self, code: str, mode: str, step_id: str, reason: str) -> None:
        subject = f"{step_id}" if step_id else "record"
        super().__init__(f"{code}: {mode or 'text_only'} / {subject}: {reason}")
        self.code = code
        self.mode = mode
        self.step_id = step_id
        self.reason = reason


@dataclass(frozen=True)
class AccessibilitySetting:
    """One mode, on or off, with the party who said so and when.

    A mode is never derived from appearance: this record has no theme field, no style
    field, and no way to pass one.
    """

    mode: Mode
    enabled: bool
    declared_by: str
    declared_at: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", parse_mode(self.mode))
        object.__setattr__(self, "enabled", _flag(self.enabled, "enabled"))
        if self.declared_by not in DECLARED_BY:
            raise ValueError(
                f"declared_by must be one of {DECLARED_BY}; a mode may not be inferred"
            )
        if not isinstance(self.declared_at, str) or not self.declared_at.strip():
            raise ValueError("declared_at is required: an undeclared mode is not a mode state")
        parse_iso8601_utc(self.declared_at)

    def statement(self) -> str:
        return (
            f"{self.mode.value}={'on' if self.enabled else 'off'} "
            f"(declared by {self.declared_by} at {self.declared_at})"
        )


def setting_from_mapping(raw: Mapping[str, object]) -> AccessibilitySetting:
    """Parse one declaration.  Unknown keys are refused *by name*, not dropped.

    This is where ``{"mode": "high_contrast", "theme": "dark"}`` dies: a theme is not a
    declaration that high contrast was asked for.
    """
    if not isinstance(raw, Mapping):
        raise ValueError("a setting must be a mapping")
    keys = {str(key) for key in raw}
    unknown = sorted(keys - SETTING_FIELDS)
    if unknown:
        raise ValueError(
            f"unknown accessibility field(s) {unknown}; a mode is declared by an operator or "
            "a default, never inferred from appearance or theme"
        )
    missing = sorted(SETTING_FIELDS - keys)
    if missing:
        raise ValueError(f"accessibility setting omits required field(s): {missing}")
    return AccessibilitySetting(
        mode=raw["mode"],  # type: ignore[arg-type]
        enabled=raw["enabled"],  # type: ignore[arg-type]
        declared_by=raw["declared_by"],  # type: ignore[arg-type]
        declared_at=raw["declared_at"],  # type: ignore[arg-type]
    )


def settings_from_declarations(
    raws: Iterable[Mapping[str, object]],
) -> tuple[AccessibilitySetting, ...]:
    """Parse a batch, refusing a mode declared twice."""
    settings = tuple(setting_from_mapping(raw) for raw in raws)
    counts: dict[Mode, int] = {}
    for setting in settings:
        counts[setting.mode] = counts.get(setting.mode, 0) + 1
    duplicated = sorted(mode.value for mode, count in counts.items() if count > 1)
    if duplicated:
        raise ValueError(f"mode(s) declared more than once: {duplicated}")
    return settings


@dataclass(frozen=True)
class AssistiveTechObservation:
    """A screen reader that was actually seen connected, with the method used."""

    product: str
    connected: bool
    method: str = ""
    observed_at: str = ""
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.product, str) or not self.product.strip():
            raise ValueError("product is required")
        object.__setattr__(self, "product", self.product.strip())
        object.__setattr__(self, "connected", _flag(self.connected, "connected"))
        refs = tuple(str(ref).strip() for ref in self.evidence_refs)
        if any(not ref for ref in refs):
            raise ValueError("evidence refs must be non-empty")
        object.__setattr__(self, "evidence_refs", refs)
        object.__setattr__(self, "method", str(self.method).strip())
        object.__setattr__(self, "observed_at", str(self.observed_at).strip())
        if self.connected:
            if not self.method:
                raise ValueError("a connected assistive technology must name the method")
            if not self.observed_at:
                raise ValueError("a connected assistive technology must be timestamped")
            parse_iso8601_utc(self.observed_at)
            if not refs:
                raise ValueError("a connected assistive technology needs evidence")


@dataclass(frozen=True)
class AssistiveTechInventory:
    """What AT this machine has — and whether anyone looked.

    The default is *nobody looked* (``checked=False``).  That is not the same as
    "absent": claiming the absence of screen readers needs an enumeration method of its
    own, and until then screen-reader support stays ``NOT_CHECKED`` rather than FAIL.
    """

    entries: tuple[AssistiveTechObservation, ...] = ()
    checked: bool = False
    method: str = ""
    observed_at: str = ""

    def __post_init__(self) -> None:
        entries = tuple(self.entries)
        for entry in entries:
            if not isinstance(entry, AssistiveTechObservation):
                raise ValueError("inventory entries must be AssistiveTechObservation")
        object.__setattr__(self, "entries", entries)
        object.__setattr__(self, "checked", _flag(self.checked, "checked"))
        object.__setattr__(self, "method", str(self.method).strip())
        object.__setattr__(self, "observed_at", str(self.observed_at).strip())
        if self.checked and not self.method:
            raise ValueError("an inventory reporting 'nothing found' must say how it looked")
        if self.observed_at:
            parse_iso8601_utc(self.observed_at)

    @property
    def connected_products(self) -> tuple[str, ...]:
        return tuple(entry.product for entry in self.entries if entry.connected)

    @property
    def has_assistive_tech(self) -> bool:
        return bool(self.connected_products)


@dataclass(frozen=True)
class TaskStep:
    """One step of a task, described by what it demands of the user.

    ``contrast_dependent`` and ``animated`` are declared facts about the step, not
    computed from a theme; a high-contrast or reduced-motion declaration is therefore
    answerable rather than cosmetic.
    """

    step_id: str
    instruction: str
    channels: tuple[str, ...] = ("text", "keyboard")
    label: str = ""
    voice_required: bool = False
    pointer_required: bool = False
    contrast_dependent: bool = False
    animated: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.step_id, str) or not self.step_id.strip():
            raise ValueError("step_id is required")
        object.__setattr__(self, "step_id", self.step_id.strip())
        if not isinstance(self.instruction, str) or not self.instruction.strip():
            raise ValueError("a step must carry its instruction text")
        object.__setattr__(self, "instruction", self.instruction.strip())
        object.__setattr__(self, "label", str(self.label).strip())
        object.__setattr__(self, "channels", _channel_tuple(self.channels, "channels"))
        for name in ("voice_required", "pointer_required", "contrast_dependent", "animated"):
            object.__setattr__(self, name, _flag(getattr(self, name), name))

    @property
    def needs_voice(self) -> bool:
        """Whether this step can only be done by speaking or by hearing."""
        return self.voice_required or bool(VOICE_CHANNELS & set(self.channels))

    def gaps_for(self, mode: object) -> tuple[str, ...]:
        """Why this step cannot run under ``mode`` — or ``()`` when it can."""
        parsed = parse_mode(mode)
        if parsed is Mode.KEYBOARD_ONLY:
            if self.pointer_required or "pointer" in self.channels:
                return (
                    f"{self.step_id} needs a pointer, which keyboard-only operation does not "
                    "assume",
                )
            return ()
        if parsed is Mode.SCREEN_READER:
            if not self.label:
                return (
                    f"{self.step_id} has no accessible name (label), so a screen reader "
                    "announces nothing",
                )
            return ()
        if parsed is Mode.HIGH_CONTRAST:
            if self.contrast_dependent:
                return (f"{self.step_id} conveys meaning by colour or contrast alone",)
            return ()
        if parsed is Mode.REDUCED_MOTION:
            if self.animated:
                return (f"{self.step_id} requires animation to be seen",)
            return ()
        outside = sorted(set(self.channels) - set(TEXT_ONLY_CHANNELS))
        if self.pointer_required and "pointer" not in outside:
            outside = outside + ["pointer"]
        if self.needs_voice or outside:
            return (
                f"{self.step_id} needs "
                f"{', '.join(outside) or 'voice'}, which text-only recovery does not provide",
            )
        return ()


@dataclass(frozen=True)
class TextOnlyPlan:
    """A task plan that is complete without speech, audio, an avatar or a pointer.

    Construction refuses a non-conforming step.  There is no flag that lets one in, so
    :func:`complete_text_only_plan` can never be handed a plan that quietly needs voice.
    """

    objective: str
    steps: tuple[TaskStep, ...]
    plan_id: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.objective, str) or not self.objective.strip():
            raise ValueError("a plan states its objective")
        steps = tuple(self.steps)
        if not steps:
            raise ValueError("a plan needs at least one step")
        for step in steps:
            if not isinstance(step, TaskStep):
                raise ValueError("plan steps must be TaskStep records")
            for gap in step.gaps_for(Mode.TEXT_ONLY):
                raise AccessibilityGap("HZ_ACCESS_VOICE_REQUIRED", Mode.TEXT_ONLY.value, step.step_id, gap)
        ids = [step.step_id for step in steps]
        if len(set(ids)) != len(ids):
            raise ValueError("step ids must be unique within a plan")
        object.__setattr__(self, "steps", steps)
        if not self.plan_id:
            object.__setattr__(self, "plan_id", stable_id("plan", self.objective.strip(), *ids))


def text_only_plan(objective: str, steps: Sequence[TaskStep], plan_id: str = "") -> TextOnlyPlan:
    """Build a plan, refusing any step that would need speech, audio or a pointer."""
    return TextOnlyPlan(objective=objective, steps=tuple(steps), plan_id=plan_id)


@dataclass(frozen=True)
class ModeSupport:
    """One mode's declared state plus its support passport."""

    mode: Mode
    setting: AccessibilitySetting
    passport: Passport

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", parse_mode(self.mode))
        if not isinstance(self.setting, AccessibilitySetting):
            raise ValueError("setting must be an AccessibilitySetting")
        if self.setting.mode is not self.mode:
            raise ValueError("setting and support record name different modes")
        if not isinstance(self.passport, Passport):
            raise ValueError("support must be a Passport")
        if self.passport.subject_kind != "accessibility_mode":
            raise ValueError("an accessibility passport must declare its subject kind")

    @property
    def supported(self) -> bool:
        """True only for a measured PASS.  ``NOT_CHECKED`` is not support."""

        return self.passport.passes


def mode_support(
    setting: AccessibilitySetting,
    measurement: Optional[Measurement] = None,
    assistive_tech: Optional[AssistiveTechInventory] = None,
    verdict: object = None,
) -> ModeSupport:
    """The support passport for one declared mode.

    ``NOT_CHECKED`` is the default for every mode: a mode being *switchable* is not
    evidence that the shipped screens work under it.  For screen reader the state stays
    ``NOT_CHECKED`` unless an AT product was observed connected here — no argument
    available to the caller produces PASS on a machine with no AT installed.
    """
    subject = f"accessibility:{setting.mode.value}"
    products = assistive_tech.connected_products if assistive_tech is not None else ()
    unchecked_reason = ""
    if assistive_tech is not None and not assistive_tech.checked:
        unchecked_reason = "no assistive-technology enumeration was performed on this machine"

    def unchecked(missing: Sequence[str], reason: str = "") -> ModeSupport:
        return ModeSupport(
            mode=setting.mode,
            setting=setting,
            passport=not_checked_passport(
                subject,
                subject_kind="accessibility_mode",
                missing=tuple(missing),
                reason=reason or unchecked_reason,
            ),
        )

    if measurement is None:
        missing = [f"a {setting.mode.value} qualification pass over the shipped screens"]
        if setting.mode is Mode.SCREEN_READER and not products:
            missing.insert(0, AT_REQUIRED_FOR_PASS)
        return unchecked(missing)
    if verdict is None:
        return unchecked(("a recorded verdict for the qualification pass",))
    if setting.mode is Mode.SCREEN_READER and not products:
        return unchecked(
            (
                AT_REQUIRED_FOR_PASS,
                "a qualification pass naming the assistive technology it used",
            ),
            reason=(
                "a screen-reader PASS with no assistive technology on this machine is a "
                "false claim, not a result"
            ),
        )
    state = parse_passport_state(verdict)
    if state is PassportState.NOT_CHECKED:
        return unchecked(("a recorded verdict for the qualification pass",))
    return ModeSupport(
        mode=setting.mode,
        setting=setting,
        passport=Passport(
            subject=subject,
            state=state,
            subject_kind="accessibility_mode",
            measurement=measurement,
            reason=(
                ""
                if state is PassportState.PASS
                else ("; ".join(measurement.unmet) or measurement.notes)
            ),
        ),
    )


@dataclass(frozen=True)
class TaskOutcome:
    """What running a plan produced.  ``support`` is the pre-existing state, unchanged.

    ``used_voice`` is always ``False`` for a completed HZ-056 outcome;
    ``voice_available`` records that voice *could* have been used, which is the honest
    way to state that it was not needed.
    """

    plan_id: str
    completed: bool
    used_voice: bool
    voice_available: bool
    steps_completed: int
    modes_active: tuple[str, ...]
    refusals: tuple[str, ...] = ()
    support: tuple[ModeSupport, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "completed", _flag(self.completed, "completed"))
        object.__setattr__(self, "used_voice", _flag(self.used_voice, "used_voice"))
        object.__setattr__(self, "voice_available", _flag(self.voice_available, "voice_available"))
        if self.completed and self.used_voice:
            raise ValueError(
                "an outcome that used voice is not a HZ-056 result: the requirement is that "
                "this work completes without speech"
            )
        if self.completed and self.refusals:
            raise ValueError("a completed outcome reports no refusals")
        if self.steps_completed < 0:
            raise ValueError("steps_completed cannot be negative")
        for entry in self.support:
            if not isinstance(entry, ModeSupport):
                raise ValueError("support entries must be ModeSupport records")

    @property
    def screen_reader_verified(self) -> bool:
        """Whether screen-reader behaviour was measured — independent of completion."""
        for entry in self.support:
            if entry.mode is Mode.SCREEN_READER:
                return entry.passport.passes
        return False

    def support_for(self, mode: object) -> Passport:
        parsed = parse_mode(mode)
        for entry in self.support:
            if entry.mode is parsed:
                return entry.passport
        raise ValueError(f"no support record for {parsed.value}")


def complete_text_only_plan(
    plan: TextOnlyPlan,
    settings: Sequence[AccessibilitySetting] = (),
    *,
    voice_available: bool = False,
    support: Sequence[ModeSupport] = (),
) -> TaskOutcome:
    """Run the plan under every enabled mode, with or without voice available.

    Each enabled mode is checked against each step.  Any gap raises
    :class:`AccessibilityGap` naming the mode and the step, so a plan that only works
    with the accessibility features *off* is refused rather than reported as a pass.
    """
    if not isinstance(plan, TextOnlyPlan):
        raise ValueError("complete_text_only_plan takes a TextOnlyPlan")
    active = tuple(setting for setting in settings if setting.enabled)
    gaps: list[tuple[str, str, str]] = []
    for setting_entry in active:
        for step in plan.steps:
            for gap in step.gaps_for(setting_entry.mode):
                gaps.append((setting_entry.mode.value, step.step_id, gap))
    if gaps:
        mode_value, step_id, _ = gaps[0]
        raise AccessibilityGap(
            "HZ_ACCESS_MODE_GAP",
            mode_value,
            step_id,
            "; ".join(gap[2] for gap in gaps),
        )
    return TaskOutcome(
        plan_id=plan.plan_id,
        completed=True,
        used_voice=False,
        voice_available=voice_available,
        steps_completed=len(plan.steps),
        modes_active=tuple(sorted(setting.mode.value for setting in active)),
        refusals=(),
        support=tuple(support),
    )
