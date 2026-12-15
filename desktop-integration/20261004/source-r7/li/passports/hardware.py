"""Hardware and CPU-specialization passports — HZ-055 (LINUX_SPEC "Hardware profiles",
"Desktop product and compatibility", release gate 12).

The spec sentence this module is built around:

*"The compatibility broker records each important app, game, peripheral and hardware
profile as PASS, PARTIAL, FAIL or NOT_CHECKED."*

and the non-negotiable that follows it: **absent devices never PASS**.

Why the four states are not a boolean
-------------------------------------
The estate's recurring defect is a *skipped precondition rendered as success*: a record
whose required device was never observed flows through ``if passport:`` or
``passport.is_ok`` and comes out the far side as "supported".  Three structural rules
make that unrepresentable here rather than merely discouraged:

1. :class:`Passport` defines ``__bool__`` to **raise** :class:`TypeError`.  There is no
   truthy coercion path at all — ``if passport:`` is a hard error in every state, PASS
   included, so a caller is forced to name the state it means.
2. There is no ``is_ok`` / ``state_is_ok`` / ``supported`` helper.  The only success
   predicate is :attr:`Passport.passes`, and it is ``True`` for exactly one state
   (``PASS``).  ``PARTIAL``, ``FAIL`` and ``NOT_CHECKED`` all report ``False``; the
   tests assert that per state, not as a table of expected booleans someone can edit.
3. A :class:`Passport` cannot be *built* into PASS, nor *promoted* into PASS, without a
   :class:`Measurement` (method + evidence + timestamp + verifier) and a
   :class:`DeviceIdentity` that is present and identical to the one the passport names.
   :func:`promote` has no ``force``, ``assume`` or ``default`` parameter, and the
   promotion codes are closed: ``HZ_PROMOTION_NOT_MEASURED``,
   ``HZ_PROMOTION_DEVICE_ABSENT``, ``HZ_PROMOTION_DEVICE_MISMATCH``,
   ``HZ_PROMOTION_INFERRED_METHOD``, ``HZ_PROMOTION_TARGET_ILLEGAL``.

``NOT_CHECKED`` is the honest default: :func:`not_checked_passport` is the constructor
every other module in this package falls back to, and it always carries a ``reason``
naming the measurement that is missing.

Offline and side-effect free: nothing here reads the machine, opens a socket, touches
``state/``, or shells out.  Observations are handed in by the caller.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Sequence

from li.hz.values import BusinessValueError, parse_iso8601_utc, stable_id

__all__ = [
    "DeviceIdentity",
    "CpuFeatureObservation",
    "Measurement",
    "Passport",
    "PassportState",
    "RenderedPassport",
    "PromotionRefused",
    "PASSPORT_STATES",
    "PASSPORT_SUBJECT_KINDS",
    "DEVICE_KINDS",
    "SUCCESS_STATES",
    "NON_SUCCESS_STATES",
    "RENDER_TONES",
    "TONE_OK",
    "TONE_PARTIAL",
    "TONE_FAIL",
    "TONE_NOT_CHECKED",
    "PROMOTION_CODES",
    "PROMOTION_DEVICE_ABSENT",
    "PROMOTION_DEVICE_MISMATCH",
    "PROMOTION_INFERRED_METHOD",
    "PROMOTION_NOT_MEASURED",
    "PROMOTION_TARGET_ILLEGAL",
    "cpu_specialization_passport",
    "is_inferential_method",
    "not_checked_passport",
    "parse_passport_state",
    "render_passport",
    "promote",
    "validate_measurement_for",
]


class PassportState(str, Enum):
    """The four recorded states, exactly.  Nothing else may ever be stored."""

    PASS = "PASS"
    PARTIAL = "PARTIAL"
    FAIL = "FAIL"
    NOT_CHECKED = "NOT_CHECKED"


#: The closed value set.  A fifth state (``SKIPPED``, ``ASSUMED``, ``N_A``) would be a
#: way to record "we did not check" in a word that reads like a verdict, so it is not
#: representable.
PASSPORT_STATES: frozenset[str] = frozenset(member.value for member in PassportState)

#: The only state that means "this works".  Kept as a one-element set so a reviewer can
#: see at a glance that no other state is ever folded into success.
SUCCESS_STATES: frozenset[str] = frozenset({PassportState.PASS.value})

#: The states that must never render as success (§13 non-negotiable "NOT_CHECKED /
#: UNAVAILABLE / DISABLED are never success").
NON_SUCCESS_STATES: frozenset[str] = PASSPORT_STATES - SUCCESS_STATES

#: What a passport may be *about*.  ``compatibility_route`` is the shape
#: :mod:`li.passports.compatibility` uses, ``distro_lineage`` the shape
#: :mod:`li.passports.distro` uses; both are declared here so there is one state machine
#: and one evidence rule for the whole estate.
PASSPORT_SUBJECT_KINDS: tuple[str, ...] = (
    "hardware",
    "cpu_specialization",
    "compatibility_route",
    "distro_lineage",
    "accessibility_mode",
    "expansion",
)

DEVICE_KINDS: tuple[str, ...] = (
    "cpu",
    "gpu",
    "audio_input",
    "audio_output",
    "display",
    "storage",
    "network",
    "power",
    "peripheral",
)

TONE_OK = "ok"
TONE_PARTIAL = "partial"
TONE_FAIL = "fail"
TONE_NOT_CHECKED = "not_checked"
RENDER_TONES: tuple[str, ...] = (TONE_OK, TONE_PARTIAL, TONE_FAIL, TONE_NOT_CHECKED)

PROMOTION_NOT_MEASURED = "HZ_PROMOTION_NOT_MEASURED"
PROMOTION_DEVICE_ABSENT = "HZ_PROMOTION_DEVICE_ABSENT"
PROMOTION_DEVICE_MISMATCH = "HZ_PROMOTION_DEVICE_MISMATCH"
PROMOTION_INFERRED_METHOD = "HZ_PROMOTION_INFERRED_METHOD"
PROMOTION_TARGET_ILLEGAL = "HZ_PROMOTION_TARGET_ILLEGAL"
PROMOTION_CODES: frozenset[str] = frozenset(
    {
        PROMOTION_NOT_MEASURED,
        PROMOTION_DEVICE_ABSENT,
        PROMOTION_DEVICE_MISMATCH,
        PROMOTION_INFERRED_METHOD,
        PROMOTION_TARGET_ILLEGAL,
    }
)

#: A "method" that admits it inferred the answer is not a measurement.  Names are
#: matched so ``"inferred from package presence"`` cannot be recorded as the way a PASS
#: was established.
_INFERENTIAL_RE = re.compile(
    r"\b(infer\w*|assum\w*|guess\w*|presum\w*|expected|should work|by default|package present)\b",
    re.I,
)

#: Placeholder copy that must never satisfy an evidence or reason requirement.
_PLACEHOLDER_RE = re.compile(r"^\s*(?:-|n/?a|tbd|todo|unknown|none|null|pending|)\s*$", re.I)


def parse_passport_state(value: object) -> PassportState:
    """Strict parse: exactly the four declared states, case-insensitive on the value.

    Anything else — ``"OK"``, ``"SKIPPED"``, ``""``, ``True``, ``None`` — raises.  A
    boolean is refused explicitly: ``True`` must not become ``PASS``.
    """
    if isinstance(value, PassportState):
        return value
    if isinstance(value, bool):
        raise ValueError("a bool is not a passport state; PASS is not True")
    if not isinstance(value, str):
        raise ValueError("a passport state must be a string naming one of the four states")
    text = value.strip().upper()
    if text not in PASSPORT_STATES:
        raise ValueError(f"passport state must be one of {sorted(PASSPORT_STATES)}, got {value!r}")
    return PassportState(text)


def is_inferential_method(method: object) -> bool:
    """True when a claimed measurement method admits it inferred the result."""
    return isinstance(method, str) and bool(_INFERENTIAL_RE.search(method))


def _require_text(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} is required")
    if _PLACEHOLDER_RE.match(value):
        raise ValueError(f"{field_name} may not be a placeholder ({value!r})")
    return value.strip()


def _require_text_tuple(value: object, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)):
        raise ValueError(f"{field_name} must be a sequence of strings")
    items = tuple(str(item).strip() for item in value)
    if any(not item for item in items):
        raise ValueError(f"{field_name} entries must be non-empty")
    return items


def _require_iso(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} is required")
    try:
        parse_iso8601_utc(value)
    except BusinessValueError as exc:
        raise ValueError(f"{field_name} is not an ISO-8601 timestamp: {exc}") from exc
    return value.strip()


@dataclass(frozen=True)
class DeviceIdentity:
    """What the machine actually has, as observed — including that it has *nothing*.

    ``present`` is the field that decides whether a device-dependent passport can ever
    be PASS.  ``method`` is mandatory because "the device is present" is itself a
    measurement (enumeration, ``lspci``, ``pactl list sinks``), never a default.
    """

    device_id: str
    kind: str
    present: bool
    method: str = ""
    vendor: str = ""
    model: str = ""
    observed_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "device_id", _require_text(self.device_id, "device_id"))
        if self.kind not in DEVICE_KINDS:
            raise ValueError(f"device kind must be one of {DEVICE_KINDS}, got {self.kind!r}")
        if type(self.present) is not bool:
            raise ValueError("present must be a bool: a device either was observed or was not")
        object.__setattr__(self, "method", self.method.strip())
        if self.present and not self.method:
            raise ValueError("a present device must say how presence was observed (method)")
        if self.observed_at:
            _require_iso(self.observed_at, "observed_at")
        elif self.present:
            raise ValueError("a present device must carry observed_at")
        object.__setattr__(self, "vendor", self.vendor.strip())
        object.__setattr__(self, "model", self.model.strip())

    @property
    def observed(self) -> bool:
        """The only device predicate: a device that was actually seen."""
        return self.present and bool(self.method) and bool(self.observed_at)

    def label(self) -> str:
        identity = " ".join(part for part in (self.vendor, self.model) if part)
        return f"{self.kind} {self.device_id}" + (f" ({identity})" if identity else "")


@dataclass(frozen=True)
class CpuFeatureObservation:
    """A CPU feature as seen by the running binary, not by the marketing sheet.

    ``declared_by_cpu`` (CPUID says the bit is set) and ``usable_by_this_build`` (this
    interpreter/binary can actually execute the path) are deliberately separate fields.
    A PASS needs both *and* a measured result; either alone is a ``NOT_CHECKED``.
    """

    feature: str
    declared_by_cpu: bool
    usable_by_this_build: bool
    method: str = ""
    observed_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "feature", _require_text(self.feature, "feature"))
        for name in ("declared_by_cpu", "usable_by_this_build"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        object.__setattr__(self, "method", self.method.strip())
        if (self.declared_by_cpu or self.usable_by_this_build) and not self.method:
            raise ValueError("a positive CPU feature observation must name its method")
        if self.observed_at:
            _require_iso(self.observed_at, "observed_at")

    @property
    def observed(self) -> bool:
        return bool(self.method) and bool(self.observed_at)


@dataclass(frozen=True)
class Measurement:
    """The evidence a PASS rests on.  All four parts are mandatory, no defaults."""

    method: str
    evidence_refs: tuple[str, ...]
    measured_at: str
    verifier: str
    device: Optional[DeviceIdentity] = None
    unmet: tuple[str, ...] = ()
    notes: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "method", _require_text(self.method, "method"))
        if is_inferential_method(self.method):
            raise ValueError(f"method is not a measurement, it is an inference: {self.method!r}")
        refs = _require_text_tuple(self.evidence_refs, "evidence_refs")
        if not refs:
            raise ValueError("a measurement needs at least one evidence ref")
        object.__setattr__(self, "evidence_refs", refs)
        object.__setattr__(self, "measured_at", _require_iso(self.measured_at, "measured_at"))
        object.__setattr__(self, "verifier", _require_text(self.verifier, "verifier"))
        if self.device is not None and not isinstance(self.device, DeviceIdentity):
            raise ValueError("measurement device must be a DeviceIdentity")
        object.__setattr__(self, "unmet", _require_text_tuple(self.unmet, "unmet"))
        object.__setattr__(self, "notes", str(self.notes).strip())

    @property
    def is_measurement(self) -> bool:
        """Structurally always true; present so the *type* is the guarantee.

        There is no way to build a half-measurement: an empty ``evidence_refs`` or an
        inferential ``method`` raises at construction, so the only remaining question a
        caller can ask is which state this measurement supports.
        """
        return True


@dataclass(frozen=True)
class Passport:
    """One recorded verdict about one subject.

    Fields required by HZ-055: ``subject``, ``state``, ``method``, ``evidence_refs``,
    device identity, ``measured_at`` and ``verifier`` — the last three populated from
    the :class:`Measurement`, so a passport can never carry a timestamp that disagrees
    with the evidence behind it.
    """

    subject: str
    state: PassportState
    subject_kind: str = "hardware"
    requires_device: bool = False
    measurement: Optional[Measurement] = None
    device: Optional[DeviceIdentity] = None
    reason: str = ""
    passport_id: str = ""
    limits: tuple[str, ...] = ()
    labels: tuple[str, ...] = field(default=(), repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "subject", _require_text(self.subject, "subject"))
        if self.subject_kind not in PASSPORT_SUBJECT_KINDS:
            raise ValueError(f"subject_kind must be one of {PASSPORT_SUBJECT_KINDS}")
        if type(self.requires_device) is not bool:
            raise ValueError("requires_device must be a bool")
        state = parse_passport_state(self.state)
        if not isinstance(self.measurement, (Measurement, type(None))):
            raise ValueError("measurement must be a Measurement or None")
        if self.device is not None and not isinstance(self.device, DeviceIdentity):
            raise ValueError("device must be a DeviceIdentity or None")
        if state is not PassportState.NOT_CHECKED and self.measurement is None:
            raise ValueError(
                f"a {state.value} passport records a measurement; a record with no "
                "measurement is NOT_CHECKED"
            )
        if state is PassportState.NOT_CHECKED and self.measurement is not None:
            raise ValueError(
                "a NOT_CHECKED record carries no measurement — if something was measured, "
                "record what it showed instead of hiding it behind an unchecked state"
            )
        if state is PassportState.NOT_CHECKED:
            reason = _require_text(self.reason, "reason")
            object.__setattr__(self, "reason", reason)
        else:
            self._validate_measurement(state)
        if self.device is not None and self.measurement is not None:
            if self.measurement.device is not None and self.measurement.device != self.device:
                raise ValueError("passport device and measurement device disagree")
        elif self.device is None and self.measurement is not None:
            object.__setattr__(self, "device", self.measurement.device)
        object.__setattr__(self, "state", state)
        object.__setattr__(self, "limits", _require_text_tuple(self.limits, "limits"))
        object.__setattr__(self, "labels", _require_text_tuple(self.labels, "labels"))
        if not self.passport_id:
            object.__setattr__(
                self,
                "passport_id",
                stable_id("passport", self.subject_kind, self.subject, state.value),
            )
        else:
            object.__setattr__(self, "passport_id", _require_text(self.passport_id, "passport_id"))

    # -- the measurement rules that belong to a state -------------------------------
    def _validate_measurement(self, state: PassportState) -> None:
        measurement = self.measurement
        assert measurement is not None  # set by the caller
        if state is PassportState.PASS:
            if not measurement.evidence_refs:
                raise ValueError("PASS requires evidence")
            if is_inferential_method(measurement.method):
                raise ValueError("PASS may not rest on an inferred method")
            if self.requires_device:
                if self.device is None:
                    raise ValueError(
                        "PASS requires the device this passport is about to be observed; "
                        "an absent or unobserved device never PASSes"
                    )
                if not self.device.observed:
                    raise ValueError("PASS requires an observed present device")
                if measurement.device is None:
                    raise ValueError("PASS must record which device was measured")
                if measurement.device.device_id != self.device.device_id:
                    raise ValueError("PASS was measured on a different device than it names")
        if state is PassportState.PARTIAL and not measurement.unmet:
            raise ValueError(
                "PARTIAL requires the unmet requirement(s); an unmet-and-undocumented "
                "record is NOT_CHECKED, not PARTIAL"
            )
        if state is PassportState.FAIL and not measurement.unmet and not measurement.notes:
            raise ValueError("FAIL must say what failed (unmet requirements or notes)")

    # -- the only success predicate in this module ---------------------------------
    @property
    def passes(self) -> bool:
        """True for ``PASS`` and for nothing else.

        ``PARTIAL`` and ``NOT_CHECKED`` are explicitly *not* success: a partial result
        with three unmet requirements and an untested route both read as ``False`` to a
        caller deciding whether to offer a feature.
        """
        return self.state is PassportState.PASS

    @property
    def required_device_absent(self) -> bool:
        """The device this passport needs was observed *not* to exist."""
        return self.requires_device and self.device is not None and not self.device.present

    @property
    def blocker(self) -> str:
        """What is missing.  Empty only for a PASS record."""
        if self.state is PassportState.PASS:
            return ""
        if self.state is PassportState.NOT_CHECKED:
            return self.reason
        if self.state is PassportState.PARTIAL:
            assert self.measurement is not None
            return "unmet: " + ", ".join(self.measurement.unmet)
        assert self.measurement is not None
        return "failed: " + (", ".join(self.measurement.unmet) or self.measurement.notes)

    def __bool__(self) -> bool:  # pragma: no cover - the raise *is* the behaviour
        raise TypeError(
            "a Passport has no truth value; test .passes (PASS only) or compare .state "
            "against PassportState — NOT_CHECKED must not be reachable as 'true'"
        )

    # -- public shape --------------------------------------------------------------
    def to_public_dict(self) -> dict[str, object]:
        """Wire shape a UI renders.  ``success`` is derived from ``state`` only."""
        return {
            "passport_id": self.passport_id,
            "subject": self.subject,
            "subject_kind": self.subject_kind,
            "state": self.state.value,
            "success": self.passes,
            "requires_device": self.requires_device,
            "device": None if self.device is None else self.device.device_id,
            "device_present": None if self.device is None else self.device.present,
            "method": None if self.measurement is None else self.measurement.method,
            "evidence_refs": [] if self.measurement is None else list(self.measurement.evidence_refs),
            "measured_at": None if self.measurement is None else self.measurement.measured_at,
            "verifier": None if self.measurement is None else self.measurement.verifier,
            "unmet": [] if self.measurement is None else list(self.measurement.unmet),
            "limits": list(self.limits),
            "blocker": self.blocker,
            "reason": self.reason,
        }


def not_checked_passport(
    subject: str,
    *,
    subject_kind: str = "hardware",
    missing: Sequence[str] = (),
    device: Optional[DeviceIdentity] = None,
    requires_device: bool = False,
    reason: str = "",
    limits: Sequence[str] = (),
) -> Passport:
    """The honest starting record for anything that has not been measured.

    ``missing`` names the measurement(s) still required; the reason always carries them
    so a UI cannot render an empty ``NOT_CHECKED`` cell that looks like a pass.
    """
    named = tuple(str(item).strip() for item in missing if str(item).strip())
    if device is not None and not device.present:
        absent_note = f"required device {device.device_id} is absent"
        named = named + (absent_note,) if absent_note not in named else named
    text = reason.strip() if isinstance(reason, str) else ""
    if named:
        text = (text + "; " if text else "") + "missing measurement: " + ", ".join(named)
    if not text:
        raise ValueError("a NOT_CHECKED passport must say what was not checked")
    return Passport(
        subject=subject,
        state=PassportState.NOT_CHECKED,
        subject_kind=subject_kind,
        requires_device=requires_device or (device is not None),
        device=device,
        reason=text,
        limits=tuple(limits),
    )


def cpu_specialization_passport(
    feature: str,
    observation: Optional[CpuFeatureObservation] = None,
    measurement: Optional[Measurement] = None,
    verdict: object = None,
) -> Passport:
    """HZ-055's CPU-specialization half: a feature bit is not a measured specialization.

    Decision table (no row is inferred from a neighbouring row):

    =============================================  ==========================
    what is available                              state
    =============================================  ==========================
    nothing at all                                 ``NOT_CHECKED``
    CPUID bit only, no measurement                 ``NOT_CHECKED`` (naming the benchmark)
    measurement, no explicit ``verdict``           ``NOT_CHECKED`` (naming the verdict)
    measurement + verdict, not usable on build     ``NOT_CHECKED``
    measurement + verdict, usable and observed     that verdict
    =============================================  ==========================

    A *measured* kernel/CPU feature with no verdict recorded is still ``NOT_CHECKED``:
    the number has to be read and signed off by someone, which is what ``verdict`` is.
    """
    if observation is None and measurement is None:
        return not_checked_passport(
            feature,
            subject_kind="cpu_specialization",
            missing=("cpu feature observation", "specialization benchmark"),
        )
    if measurement is None:
        missing = ["specialization benchmark on this build"]
        if observation is not None and not observation.usable_by_this_build:
            missing.insert(0, f"{feature} is not usable by this build")
        return not_checked_passport(
            feature,
            subject_kind="cpu_specialization",
            missing=missing,
        )
    if verdict is None:
        return not_checked_passport(
            feature,
            subject_kind="cpu_specialization",
            missing=("a recorded verdict for the benchmark result",),
        )
    if observation is None or not (observation.declared_by_cpu and observation.usable_by_this_build):
        return not_checked_passport(
            feature,
            subject_kind="cpu_specialization",
            missing=(f"{feature} is usable by this build",),
        )
    device = measurement.device
    if device is None:
        if not observation.observed_at:
            return not_checked_passport(
                feature,
                subject_kind="cpu_specialization",
                missing=("a timestamped cpu feature observation",),
            )
        device = DeviceIdentity(
            device_id=f"cpu:{observation.feature}",
            kind="cpu",
            present=True,
            method=observation.method,
            observed_at=observation.observed_at,
        )
    state = parse_passport_state(verdict)
    if state is PassportState.NOT_CHECKED or measurement.device is None:
        missing = (
            ("a recorded verdict for the benchmark result",)
            if state is PassportState.NOT_CHECKED
            else ("a benchmark that names the CPU it ran on",)
        )
        return not_checked_passport(
            feature,
            subject_kind="cpu_specialization",
            missing=missing,
            device=device,
        )
    return Passport(
        subject=feature,
        state=state,
        subject_kind="cpu_specialization",
        requires_device=True,
        measurement=measurement,
        device=device,
        reason=(
            ""
            if state is PassportState.PASS
            else (measurement.unmet[0] if measurement.unmet else measurement.notes)
        ),
    )


@dataclass(frozen=True)
class RenderedPassport:
    """What an operator sees.  ``ok`` is the only success flag and it means PASS."""

    text: str
    tone: str
    ok: bool
    state: str

    def __post_init__(self) -> None:
        if self.tone not in RENDER_TONES:
            raise ValueError("tone must be one of the declared render tones")
        if self.ok is not (self.state == PassportState.PASS.value):
            raise ValueError("a rendered passport is ok only when the state is PASS")


def render_passport(passport: Passport) -> RenderedPassport:
    """Render a verdict; ``NOT_CHECKED`` renders as an explicit, worded unknown."""
    state = passport.state.value
    if passport.state is PassportState.PASS:
        tone = TONE_OK
    elif passport.state is PassportState.PARTIAL:
        tone = TONE_PARTIAL
    elif passport.state is PassportState.FAIL:
        tone = TONE_FAIL
    else:
        tone = TONE_NOT_CHECKED
    detail = passport.blocker
    text = f"{passport.subject}: {state}" + (f" — {detail}" if detail else "")
    return RenderedPassport(text=text, tone=tone, ok=passport.passes, state=state)


def validate_measurement_for(passport: Passport, measurement: Measurement) -> str:
    """Return the empty string, or the promotion code explaining the refusal.

    Pure predicate, no exceptions: the caller that wants an exception uses
    :func:`promote`, the caller that wants a table uses this.

    The passport's *own* device observation is checked before the measurement's.  A
    record that observed the required device absent cannot be promoted by a measurement
    asserting the opposite — that would let one contradicted observation launder
    another.  Re-checking the hardware means opening a new passport from a new
    :class:`DeviceIdentity`, which is a visible act, not a silent upgrade.
    """
    if passport.requires_device:
        if passport.device is not None and not passport.device.present:
            return PROMOTION_DEVICE_ABSENT
        device = measurement.device
        if device is None:
            return PROMOTION_DEVICE_ABSENT
        if not device.present:
            return PROMOTION_DEVICE_ABSENT
        if passport.device is not None and device.device_id != passport.device.device_id:
            return PROMOTION_DEVICE_MISMATCH
    if is_inferential_method(measurement.method):
        return PROMOTION_INFERRED_METHOD
    if not measurement.evidence_refs:
        return PROMOTION_NOT_MEASURED
    return ""


def promote(
    passport: Passport,
    target: object,
    measurement: Measurement,
    *,
    verifier: str = "",
) -> Passport:
    """Move a record to a new state, or refuse with a named code.

    There is no ``force`` parameter and no path from ``NOT_CHECKED`` to ``PASS`` that
    does not go through a device that was observed present and a method that measured
    something.  ``verifier`` may only *change who signed it off*, never *whether*.
    """
    state = parse_passport_state(target)
    if state is PassportState.NOT_CHECKED:
        raise PromotionRefused(
            PROMOTION_TARGET_ILLEGAL,
            "NOT_CHECKED is not a promotion target; it is what a record starts as",
        )
    if verifier and not verifier.strip():
        raise PromotionRefused(PROMOTION_TARGET_ILLEGAL, "verifier must be non-empty or omitted")
    code = validate_measurement_for(passport, measurement)
    if code:
        raise PromotionRefused(code, _promotion_reason(passport, measurement, code))
    if state is PassportState.PARTIAL and not measurement.unmet:
        raise PromotionRefused(
            PROMOTION_NOT_MEASURED,
            "PARTIAL must name the requirement(s) that were not met; otherwise the record "
            "is NOT_CHECKED, not a partial pass",
        )
    if state is PassportState.FAIL and not measurement.unmet and not measurement.notes:
        raise PromotionRefused(
            PROMOTION_NOT_MEASURED,
            "FAIL must say what failed (unmet requirements or notes)",
        )
    device = measurement.device if passport.requires_device else passport.device
    note = measurement.notes or passport.reason
    return Passport(
        subject=passport.subject,
        state=state,
        subject_kind=passport.subject_kind,
        requires_device=passport.requires_device,
        measurement=measurement,
        device=device,
        reason=note if state is not PassportState.PASS else "",
        limits=passport.limits,
    )


def _promotion_reason(passport: Passport, measurement: Measurement, code: str) -> str:
    if code == PROMOTION_DEVICE_ABSENT:
        wanted = passport.device.device_id if passport.device is not None else passport.subject
        seen = "no device at all" if measurement.device is None else measurement.device.device_id
        return (
            f"{passport.subject} requires the device {wanted}; the measurement reports {seen}. "
            "An absent device never PASSes."
        )
    if code == PROMOTION_DEVICE_MISMATCH:
        assert passport.device is not None and measurement.device is not None
        return (
            f"{passport.subject} names device {passport.device.device_id} but was measured on "
            f"{measurement.device.device_id}"
        )
    if code == PROMOTION_INFERRED_METHOD:
        return f"the method infers rather than measures: {measurement.method}"
    return "the record carries no evidence"


class PromotionRefused(ValueError):
    """A promotion attempt that the evidence does not support."""

    def __init__(self, code: str, reason: str) -> None:
        if code not in PROMOTION_CODES:
            raise ValueError(f"unknown promotion code {code!r}")
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason
