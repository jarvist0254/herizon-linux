"""Language packs — HZ-054 (LINUX_SPEC "Voice, multilingual and accessibility").

The spec sentences this module is built around:

*"Language packs include UI, help, ASR, TTS, locale/keyboard and technical terminology.
Choose the first additional language after English based on the owner's priority, not a
guess. ... Unsupported languages remain visibly unsupported."*

Three things follow structurally, not as policy notes:

1. **Six independent facets.**  ``ui``, ``help``, ``asr``, ``tts``, ``locale`` and
   ``terminology`` are each ``ready`` or ``not_ready`` on their own evidence.  One
   finished facet never lifts the pack.
2. **Visibly unsupported.**  :class:`PackStatus` cannot be built in a non-``READY``
   state without a non-empty ``visible_unsupported_message``, and its ``translated``
   flag is ``False`` in every non-``READY`` state.  :func:`resolve_copy` is the only
   copy path a UI has: it either returns the translated string, or returns the English
   string *labelled as untranslated*.  A silent English fallback is
   :class:`SilentFallbackRefused`.
3. **The first language is an open owner decision.**  This module implements the
   mechanism parameterized by locale and records Spanish, French, German,
   Portuguese (pt-BR) and Chinese (zh-CN) as *candidates awaiting a priority*.  Every
   candidate record carries ``owner_decision_pending=True`` and
   :func:`select_first_additional_language` refuses to choose while that flag is set,
   because picking one here would be exactly the guess the spec forbids.

No ASR or TTS model is loaded, downloaded or probed here: an asset identifier is a
*declaration*, and a declaration whose reference is the English source verbatim is
reported ``not_ready`` rather than counted as translated.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from enum import Enum
from typing import Optional, Sequence

from li.hz.values import parse_iso8601_utc

__all__ = [
    "ASSET_PLACEHOLDER",
    "CANDIDATE_LOCALES",
    "FACETS",
    "FIRST_ADDITIONAL_LANGUAGE",
    "LANGUAGE_CANDIDATES",
    "SOURCE_LOCALE",
    "TRANSLATED_STATES",
    "Asset",
    "Candidate",
    "CopyResolution",
    "FacetReadiness",
    "FacetState",
    "LanguagePack",
    "OwnerDecision",
    "OwnerDecisionRequired",
    "PackAssets",
    "PackRegistry",
    "PackState",
    "PackStatus",
    "PromotionGate",
    "SilentFallbackRefused",
    "candidate_packs",
    "empty_candidate_pack",
    "english_source_pack",
    "normalize_locale",
    "pack_registry",
    "pack_registry_with",
    "pack_status",
    "promotion_gate",
    "promote_pack",
    "resolve_copy",
    "select_first_additional_language",
]

#: The six facets LINUX_SPEC names.  A pack is complete only when all six are ready.
FACETS: tuple[str, ...] = ("ui", "help", "asr", "tts", "locale", "terminology")

#: English is the source of truth, not a translation target.
SOURCE_LOCALE = "en"

ASSET_PLACEHOLDER = re.compile(r"^\s*(?:-|n/?a|tbd|todo|unknown|none|null|pending|same)\s*$", re.I)

_LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}$")


class FacetState(str, Enum):
    """One facet, on its own evidence."""

    READY = "ready"
    NOT_READY = "not_ready"


class PackState(str, Enum):
    """Pack level state.

    ``NOT_CHECKED`` is the state of a pack with *no* ready facet (including a candidate
    that has no assets at all); ``PARTIAL`` is the state of a pack where some facets are
    ready and others are not.  Neither is a success state.
    """

    READY = "ready"
    PARTIAL = "partial"
    NOT_CHECKED = "not_checked"


#: The only pack state that may be presented as translated.
TRANSLATED_STATES: frozenset[str] = frozenset({PackState.READY.value})


def normalize_locale(value: object) -> str:
    """BCP-47-ish tag, case folded as ``pt-br``/``zh-cn``; refuses anything else.

    ``pt_BR`` is accepted (a POSIX locale from a config file) and normalized;
    ``""``, ``"english"`` and ``"xyzzy-extra"`` are not.
    """
    if not isinstance(value, str):
        raise ValueError("a locale must be a string tag")
    text = value.strip().replace("_", "-")
    if not text:
        raise ValueError("a locale tag is required")
    if not _LOCALE_RE.match(text):
        raise ValueError(f"not a usable locale tag: {value!r}")
    parts = [parts0.lower() for parts0 in text.split("-")]
    if len(parts) > 1 and len(parts[-1]) == 2:
        parts[-1] = parts[-1].upper()
    normalized = "-".join(parts)
    if len(normalized) > 35:
        raise ValueError("locale tag is too long")
    return normalized


def _locale_variants(locale: str) -> tuple[str, ...]:
    """The spellings that may legitimately appear inside an asset reference."""
    primary = locale.lower()
    return (primary, primary.replace("-", "_"), primary.split("-")[0])


@dataclass(frozen=True)
class Asset:
    """One facet's asset declaration: an identifier, not a loaded model.

    ``derived_from`` names the English source the asset was produced from.  An asset
    whose ``reference`` *is* that source is the classic false translation — the English
    file renamed — and is reported ``not_ready`` with that reason.
    """

    facet: str
    reference: str
    locale: str
    derived_from: str = ""
    native_reviewed: bool = False
    notes: str = ""

    def __post_init__(self) -> None:
        if self.facet not in FACETS:
            raise ValueError(f"facet must be one of {FACETS}, got {self.facet!r}")
        if not isinstance(self.reference, str) or not self.reference.strip():
            raise ValueError("an asset must name its reference")
        object.__setattr__(self, "reference", self.reference.strip())
        object.__setattr__(self, "locale", normalize_locale(self.locale))
        object.__setattr__(self, "derived_from", str(self.derived_from).strip())
        object.__setattr__(self, "notes", str(self.notes).strip())
        if type(self.native_reviewed) is not bool:
            raise ValueError("native_reviewed must be a bool")

    def deficiency(self) -> str:
        """Why this asset is not a translation of the facet.  ``""`` when it is one."""
        if ASSET_PLACEHOLDER.match(self.reference):
            return f"the {self.facet} asset reference is a placeholder ({self.reference!r})"
        if self.derived_from and self.derived_from == self.reference:
            return (
                f"the {self.facet} asset is the English source verbatim ({self.reference}); "
                "renaming an English asset is not a translation"
            )
        variants = _locale_variants(self.locale)
        haystack = self.reference.lower()
        if not any(variant in haystack for variant in variants):
            return (
                f"the {self.facet} asset reference {self.reference!r} does not name its "
                f"locale ({self.locale}), so it cannot be told apart from the source"
            )
        if self.facet in ("asr", "tts") and re.search(r"(?:^|[^a-z])en(?:[^a-z]|$)|english", self.reference, re.I):
            return (
                f"the {self.facet} asset {self.reference!r} names an English model, so it "
                f"cannot transcribe or speak {self.locale}"
            )
        return ""

    @property
    def is_source_copy(self) -> bool:
        return bool(self.derived_from) and self.derived_from == self.reference


@dataclass(frozen=True)
class PackAssets:
    """The six facets, each present or absent.  Absent is ``None``, never a default."""

    ui: Optional[Asset] = None
    help: Optional[Asset] = None
    asr: Optional[Asset] = None
    tts: Optional[Asset] = None
    locale: Optional[Asset] = None
    terminology: Optional[Asset] = None

    def __post_init__(self) -> None:
        for facet in FACETS:
            asset = getattr(self, facet)
            if asset is None:
                continue
            if not isinstance(asset, Asset):
                raise ValueError(f"{facet} asset must be an Asset or None")
            if asset.facet != facet:
                raise ValueError(f"{facet} slot holds an asset for {asset.facet}")

    def asset_for(self, facet: str) -> Optional[Asset]:
        if facet not in FACETS:
            raise ValueError(f"{facet} is not a declared facet")
        return getattr(self, facet)

    def declared(self) -> tuple[str, ...]:
        return tuple(facet for facet in FACETS if self.asset_for(facet) is not None)

    def readiness(self, locale: str) -> tuple["FacetReadiness", ...]:
        return tuple(FacetReadiness.of(facet, locale, self.asset_for(facet)) for facet in FACETS)


@dataclass(frozen=True)
class FacetReadiness:
    """The independently-stateful facet record a pack reports with."""

    facet: str
    state: FacetState
    reason: str

    def __post_init__(self) -> None:
        if self.facet not in FACETS:
            raise ValueError(f"{self.facet} is not a declared facet")
        if not isinstance(self.state, FacetState):
            raise ValueError("facet state must be a FacetState")
        if self.state is FacetState.NOT_READY and not self.reason.strip():
            raise ValueError("a not_ready facet must say why")
        if self.state is FacetState.READY and self.reason:
            raise ValueError("a ready facet carries no reason")

    @property
    def ready(self) -> bool:
        """True for ``ready`` only — ``not_ready`` never coerces."""

        return self.state is FacetState.READY

    @classmethod
    def of(cls, facet: str, locale: str, asset: Optional[Asset]) -> "FacetReadiness":
        if asset is None:
            return cls(
                facet=facet,
                state=FacetState.NOT_READY,
                reason=(
                    f"no {facet} asset for {locale}: the {facet} content would be served in "
                    f"English while labelled {locale}"
                ),
            )
        deficiency = asset.deficiency()
        if deficiency:
            return cls(facet=facet, state=FacetState.NOT_READY, reason=deficiency)
        return cls(facet=facet, state=FacetState.READY, reason="")


@dataclass(frozen=True)
class LanguagePack:
    """A pack for one locale, plus the owner-decision flag it was created under."""

    locale: str
    english_name: str
    native_name: str
    assets: PackAssets = PackAssets()
    owner_decision_pending: bool = False
    is_source: bool = False
    declared_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "locale", normalize_locale(self.locale))
        for name in ("english_name", "native_name"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")
        if not isinstance(self.assets, PackAssets):
            raise ValueError("assets must be a PackAssets")
        for name in ("owner_decision_pending", "is_source"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if self.is_source and self.locale != SOURCE_LOCALE:
            raise ValueError("only the source locale may be marked is_source")
        if self.declared_at:
            parse_iso8601_utc(self.declared_at)

    def readiness(self) -> tuple[FacetReadiness, ...]:
        if self.is_source:
            return tuple(FacetReadiness(facet, FacetState.READY, "") for facet in FACETS)
        return self.assets.readiness(self.locale)

    def state(self) -> PackState:
        ready = sum(1 for item in self.readiness() if item.ready)
        if ready == len(FACETS):
            return PackState.READY
        if ready == 0:
            return PackState.NOT_CHECKED
        return PackState.PARTIAL


@dataclass(frozen=True)
class PackStatus:
    """What an API caller gets back.  ``translated`` is ``True`` only when READY."""

    locale: str
    state: PackState
    facets: tuple[FacetReadiness, ...]
    visible_unsupported_message: str
    owner_decision_pending: bool = False
    source_locale: str = SOURCE_LOCALE

    def __post_init__(self) -> None:
        object.__setattr__(self, "locale", normalize_locale(self.locale))
        if not isinstance(self.state, PackState):
            raise ValueError("pack state must be a PackState")
        facets = tuple(self.facets)
        if tuple(item.facet for item in facets) != FACETS:
            raise ValueError("a pack status reports all six facets, in declared order")
        object.__setattr__(self, "facets", facets)
        not_ready = tuple(item.facet for item in facets if not item.ready)
        if self.state is PackState.READY:
            if not_ready:
                raise ValueError("a READY pack may not report a not_ready facet")
            if self.visible_unsupported_message:
                raise ValueError("a READY pack has nothing to declare unsupported")
        else:
            if not self.visible_unsupported_message.strip():
                raise ValueError(
                    "an unsupported pack must carry a visible unsupported message; a blank "
                    "message is how a missing translation becomes a silent English one"
                )
            if not not_ready:
                raise ValueError("a non-READY pack must name its missing facets")
        if type(self.owner_decision_pending) is not bool:
            raise ValueError("owner_decision_pending must be a bool")

    @property
    def missing_facets(self) -> tuple[str, ...]:
        return tuple(item.facet for item in self.facets if not item.ready)

    @property
    def reasons(self) -> tuple[str, ...]:
        return tuple(item.reason for item in self.facets if item.reason)

    @property
    def translated(self) -> bool:
        """The only presentation flag.  ``PARTIAL`` and ``NOT_CHECKED`` are ``False``."""

        return self.state is PackState.READY

    def facet(self, name: str) -> FacetReadiness:
        for item in self.facets:
            if item.facet == name:
                return item
        raise ValueError(f"{name} is not a declared facet")

    def as_ui_payload(self) -> dict[str, object]:
        """Wire shape.  A renderer cannot read ``translated`` as true by omission."""
        return {
            "locale": self.locale,
            "state": self.state.value,
            "translated": self.translated,
            "visible_unsupported_message": self.visible_unsupported_message,
            "untranslated_facets": list(self.missing_facets),
            "facets": {item.facet: item.state.value for item in self.facets},
            "facet_reasons": {item.facet: item.reason for item in self.facets if item.reason},
            "owner_decision_pending": self.owner_decision_pending,
            "source_locale": self.source_locale,
        }


class SilentFallbackRefused(ValueError):
    """Someone asked for copy in a locale that has no pack, without declaring a fallback."""


@dataclass(frozen=True)
class CopyResolution:
    """The copy a UI may render, and whether it is allowed to look translated."""

    locale: str
    text: str
    presents_as_translated: bool
    labelled_untranslated: bool

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("resolved copy must carry text")
        for name in ("presents_as_translated", "labelled_untranslated"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if self.presents_as_translated and self.labelled_untranslated:
            raise ValueError("copy cannot be labelled untranslated and translated at once")
        if self.presents_as_translated and self.locale == SOURCE_LOCALE:
            raise ValueError("source-locale copy is not a translation claim")


def _unsupported_message(pack: LanguagePack, status_state: PackState, missing: Sequence[str]) -> str:
    if status_state is PackState.NOT_CHECKED:
        return (
            f"{pack.english_name} ({pack.locale}) is not supported: none of "
            f"{', '.join(FACETS)} has translated content, so everything shown is English."
        )
    return (
        f"{pack.english_name} ({pack.locale}) is partially supported: "
        f"{', '.join(missing)} are not translated — those parts are shown in English."
    )


def pack_status(pack: LanguagePack) -> PackStatus:
    """Evaluate a pack.  The result cannot present English as a translation."""
    state = pack.state()
    facets = pack.readiness()
    missing = tuple(item.facet for item in facets if not item.ready)
    if pack.is_source:
        return PackStatus(
            locale=pack.locale,
            state=PackState.READY,
            facets=facets,
            visible_unsupported_message="",
            owner_decision_pending=pack.owner_decision_pending,
        )
    return PackStatus(
        locale=pack.locale,
        state=state,
        facets=facets,
        visible_unsupported_message="" if not missing else _unsupported_message(pack, state, missing),
        owner_decision_pending=pack.owner_decision_pending,
    )


def resolve_copy(
    status: PackStatus,
    *,
    translated_copy: str = "",
    english_copy: str,
    allow_english_fallback: bool = False,
) -> CopyResolution:
    """The only copy path a UI has.

    ``READY`` -> the translated string.  Anything else -> either a refusal
    (:class:`SilentFallbackRefused`) or English copy with a visible untranslated marker.
    There is no branch that returns bare English for a non-English locale.
    """
    if not isinstance(status, PackStatus):
        raise ValueError("resolve_copy takes a PackStatus")
    if not isinstance(english_copy, str) or not english_copy.strip():
        raise ValueError("the source copy is required")
    if status.locale == SOURCE_LOCALE:
        return CopyResolution(
            locale=status.locale,
            text=english_copy,
            presents_as_translated=False,
            labelled_untranslated=False,
        )
    if status.translated:
        if not translated_copy.strip():
            raise ValueError("a READY pack must supply the translated copy")
        return CopyResolution(
            locale=status.locale,
            text=translated_copy,
            presents_as_translated=True,
            labelled_untranslated=False,
        )
    if not allow_english_fallback:
        raise SilentFallbackRefused(
            f"{status.locale} is {status.state.value}: {status.visible_unsupported_message}"
        )
    return CopyResolution(
        locale=status.locale,
        text=f"[{status.locale} not translated] {english_copy}",
        presents_as_translated=False,
        labelled_untranslated=True,
    )


@dataclass(frozen=True)
class Candidate:
    """A language awaiting the owner's priority.  Not a decision, not a roadmap."""

    locale: str
    english_name: str
    native_name: str
    owner_decision_pending: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "locale", normalize_locale(self.locale))
        if self.locale == SOURCE_LOCALE:
            raise ValueError("the source locale is not a candidate")
        if type(self.owner_decision_pending) is not bool:
            raise ValueError("owner_decision_pending must be a bool")
        if not self.owner_decision_pending:
            raise ValueError(
                "a candidate may not be marked decided here; the priority is an owner decision"
            )

    def pack(self) -> LanguagePack:
        """The candidate as a pack with no assets — which is what actually exists."""
        return LanguagePack(
            locale=self.locale,
            english_name=self.english_name,
            native_name=self.native_name,
            assets=PackAssets(),
            owner_decision_pending=True,
        )


#: The candidates the brief lists.  Recording them is not choosing among them.
LANGUAGE_CANDIDATES: tuple[Candidate, ...] = (
    Candidate(locale="es", english_name="Spanish", native_name="español"),
    Candidate(locale="fr", english_name="French", native_name="français"),
    Candidate(locale="de", english_name="German", native_name="Deutsch"),
    Candidate(locale="pt-br", english_name="Portuguese (Brazil)", native_name="português (Brasil)"),
    Candidate(locale="zh-cn", english_name="Chinese (Simplified)", native_name="简体中文"),
)

CANDIDATE_LOCALES: tuple[str, ...] = tuple(item.locale for item in LANGUAGE_CANDIDATES)


@dataclass(frozen=True)
class OwnerDecision:
    """An open question the code is not allowed to answer."""

    question: str
    options: tuple[str, ...]
    pending: bool
    decided_locale: Optional[str] = None
    decided_by: str = ""
    decided_at: str = ""
    authority: str = "OWNER"

    def __post_init__(self) -> None:
        if not self.question.strip():
            raise ValueError("an owner decision names its question")
        if len(self.options) < 2:
            raise ValueError("an owner decision lists the options it is choosing between")
        if type(self.pending) is not bool:
            raise ValueError("pending must be a bool")
        if self.authority != "OWNER":
            raise ValueError("this decision belongs to the owner, not the lane")
        if not self.pending:
            if self.decided_locale is None:
                raise ValueError("a settled decision names a locale")
            object.__setattr__(self, "decided_locale", normalize_locale(self.decided_locale))
            if self.decided_locale not in self.options:
                raise ValueError("the decided locale must be one of the options")
            if not self.decided_by.strip():
                raise ValueError("a settled decision names who settled it")
            parse_iso8601_utc(self.decided_at)
        elif self.decided_locale is not None or self.decided_by:
            raise ValueError("a pending decision carries no outcome")

    def record(self, locale: str, *, decided_by: str, decided_at: str) -> "OwnerDecision":
        """Register the owner's priority.  Only ever called with an actual decision."""
        if not decided_by.strip():
            raise ValueError("an owner decision must name the owner who made it")
        return replace(
            self,
            pending=False,
            decided_locale=normalize_locale(locale),
            decided_by=decided_by.strip(),
            decided_at=decided_at,
        )


#: The open decision.  LINUX_SPEC: choose the first additional language by the owner's
#: priority, not a guess — so this is ``pending`` and every candidate stays unranked.
FIRST_ADDITIONAL_LANGUAGE = OwnerDecision(
    question=(
        "Which language is the first additional language after English "
        "(HZ-054 promotion order)?"
    ),
    options=CANDIDATE_LOCALES,
    pending=True,
)


class OwnerDecisionRequired(ValueError):
    """The mechanism was asked to choose where only the owner may choose."""


def select_first_additional_language(
    decision: OwnerDecision = FIRST_ADDITIONAL_LANGUAGE,
) -> str:
    """The settled locale, or a refusal naming the decision that is still open."""
    if decision.pending:
        raise OwnerDecisionRequired(
            f"{decision.question} Options on record, in no order of merit: "
            f"{', '.join(decision.options)}. HZ-054 forbids guessing the owner's priority, "
            "so no language is selected by this lane."
        )
    assert decision.decided_locale is not None
    return decision.decided_locale


def empty_candidate_pack(locale: object) -> LanguagePack:
    """A candidate pack with no assets — the state every listed candidate is in today."""
    parsed = normalize_locale(locale)
    for candidate in LANGUAGE_CANDIDATES:
        if candidate.locale == parsed:
            return candidate.pack()
    return LanguagePack(
        locale=parsed,
        english_name=parsed,
        native_name=parsed,
        assets=PackAssets(),
        owner_decision_pending=True,
    )


def candidate_packs() -> tuple[LanguagePack, ...]:
    return tuple(candidate.pack() for candidate in LANGUAGE_CANDIDATES)


def english_source_pack() -> LanguagePack:
    """The source pack.  ``is_source`` so no code mistakes it for a delivered translation."""
    return LanguagePack(
        locale=SOURCE_LOCALE,
        english_name="English (source)",
        native_name="English",
        assets=PackAssets(),
        is_source=True,
    )


class PackRegistry:
    """The packs that exist, plus the status of a locale that does not have one."""

    def __init__(self, packs: Sequence[LanguagePack] = ()) -> None:
        self._packs: dict[str, LanguagePack] = {}
        for pack in packs:
            self.register(pack)

    def register(self, pack: LanguagePack) -> None:
        if not isinstance(pack, LanguagePack):
            raise ValueError("register takes a LanguagePack")
        if pack.locale in self._packs:
            raise ValueError(f"a pack for {pack.locale} is already registered")
        self._packs[pack.locale] = pack

    def locales(self) -> tuple[str, ...]:
        return tuple(sorted(self._packs))

    def pack(self, locale: object) -> Optional[LanguagePack]:
        return self._packs.get(normalize_locale(locale))

    def status(self, locale: object) -> PackStatus:
        parsed = normalize_locale(locale)
        pack = self._packs.get(parsed)
        if pack is None:
            return self._absent_status(parsed)
        return pack_status(pack)

    def _absent_status(self, locale: str) -> PackStatus:
        """No pack at all: still six facets, all not_ready, and a visible message."""
        pack = LanguagePack(
            locale=locale, english_name=locale, native_name=locale, assets=PackAssets()
        )
        return PackStatus(
            locale=locale,
            state=PackState.NOT_CHECKED,
            facets=pack.readiness(),
            visible_unsupported_message=(
                f"{locale} has no Herizon language pack: it is unsupported, and everything "
                f"shown is the {SOURCE_LOCALE} source text."
            ),
            owner_decision_pending=FIRST_ADDITIONAL_LANGUAGE.pending,
        )

    def report(self) -> tuple[PackStatus, ...]:
        return tuple(self.status(locale) for locale in self.locales())


def pack_registry() -> PackRegistry:
    """The honest registry today: the English source plus every candidate with zero assets."""
    return PackRegistry([english_source_pack(), *candidate_packs()])


def pack_registry_with(packs: Sequence[LanguagePack]) -> PackRegistry:
    """The source pack plus ``packs`` — the shape a test builds a partial pack with."""
    return PackRegistry([english_source_pack(), *packs])


@dataclass(frozen=True)
class PromotionGate:
    """HZ-054's promotion evidence for one pack.  ``eligible`` is the absence of blockers."""

    locale: str
    eligible: bool
    blocking: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "locale", normalize_locale(self.locale))
        if type(self.eligible) is not bool:
            raise ValueError("eligible must be a bool")
        blocking = tuple(str(item).strip() for item in self.blocking)
        if any(not item for item in blocking):
            raise ValueError("a blocking reason must be non-empty")
        object.__setattr__(self, "blocking", blocking)
        if self.eligible != (not blocking):
            raise ValueError("eligible is the absence of blocking reasons, nothing else")

    def statement(self) -> str:
        if self.eligible:
            return f"{self.locale}: promotion evidence complete; the priority is still the owner's"
        return f"{self.locale}: not promotable — " + "; ".join(self.blocking)


def promotion_gate(
    pack: LanguagePack,
    status: Optional[PackStatus] = None,
    decision: OwnerDecision = FIRST_ADDITIONAL_LANGUAGE,
) -> PromotionGate:
    """What HZ-054 requires before a language is promoted, stated as blockers.

    *"Promote languages individually with native-speaker-reviewed tasks, negation,
    accents, names, noisy input and action accuracy."*  None of that review is this
    lane's to assert, and the priority order is the owner's, so a complete pack still
    carries the open owner decision until one is recorded.
    """
    resolved = status if status is not None else pack_status(pack)
    if pack.is_source:
        return PromotionGate(
            locale=pack.locale,
            eligible=False,
            blocking=("the source locale is not promoted; it is the source",),
        )
    blocking: list[str] = []
    if resolved.missing_facets:
        blocking.append("facets not ready: " + ", ".join(resolved.missing_facets))
    unreviewed = tuple(
        facet
        for facet in FACETS
        if getattr(pack.assets, facet) is None
        or not getattr(pack.assets, facet).native_reviewed
    )
    if unreviewed:
        blocking.append("no native-speaker review recorded for: " + ", ".join(unreviewed))
    if decision.pending:
        blocking.append(
            "the first additional language is an open owner decision (HZ-054: by the "
            "owner's priority, not a guess)"
        )
    return PromotionGate(locale=pack.locale, eligible=not blocking, blocking=tuple(blocking))


def promote_pack(
    pack: LanguagePack,
    decision: OwnerDecision = FIRST_ADDITIONAL_LANGUAGE,
) -> str:
    """Refuse until an owner decision exists and names this locale; otherwise say so."""
    settled = select_first_additional_language(decision)
    if settled != pack.locale:
        raise OwnerDecisionRequired(
            f"{pack.locale} is not the owner's first additional language "
            f"({settled}, decided by {decision.decided_by})"
        )
    gate = promotion_gate(pack, decision=decision)
    if not gate.eligible:
        raise ValueError(gate.statement())
    return pack.locale
