"""Language packs — HZ-054.

Ownership: ``docs/verification/2026-09-24-hz004-source-file-ownership`` section B, row
``beta``.  The mechanism is parameterized by locale; **the first additional language is
an open owner decision** and is not chosen here (see
:data:`~li.i18n.packs.FIRST_ADDITIONAL_LANGUAGE`).

Depends only on :mod:`li.hz.values` for timestamp validation; nothing imports this
package back except the tests.
"""
from li.i18n.packs import (
    CANDIDATE_LOCALES,
    FACETS,
    FIRST_ADDITIONAL_LANGUAGE,
    LANGUAGE_CANDIDATES,
    SOURCE_LOCALE,
    TRANSLATED_STATES,
    Asset,
    Candidate,
    CopyResolution,
    FacetReadiness,
    FacetState,
    LanguagePack,
    OwnerDecision,
    OwnerDecisionRequired,
    PackAssets,
    PackRegistry,
    PackState,
    PackStatus,
    PromotionGate,
    SilentFallbackRefused,
    candidate_packs,
    empty_candidate_pack,
    english_source_pack,
    normalize_locale,
    pack_registry,
    pack_registry_with,
    pack_status,
    promote_pack,
    promotion_gate,
    resolve_copy,
    select_first_additional_language,
)

__all__ = [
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
    "promote_pack",
    "promotion_gate",
    "resolve_copy",
    "select_first_additional_language",
]
