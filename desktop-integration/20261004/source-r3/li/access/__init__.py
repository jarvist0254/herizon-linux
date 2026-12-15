"""Accessibility mode state — HZ-056.

Ownership: ``docs/verification/2026-09-24-hz004-source-map-and-file-ownership.md``
section B, row ``beta``.

Reuses the passport state machine from :mod:`li.passports.hardware` (one vocabulary for
PASS/PARTIAL/FAIL/NOT_CHECKED) instead of declaring a second one; adds no I/O and reads
no system settings.  See :mod:`li.access.modes` for the two structural invariants:
modes are *declared* (never inferred from a theme) and a text-only plan *cannot be built*
from a step that needs voice.
"""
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
