"""Explicit training-family identity for distinct-family recipe scaffolding.

JARVIS U08 / U09 / U10 / U24 and acceptance A10:

* U08 — two 7B seats must be verified different training lineages.
* U09 — small team seats must be distinct lineages (3 or 4).
* U10 / U24 — migration replaces compositions; this module only scaffolds
  identity checks and does **not** mutate live recipes or saved defaults.
* A10 — negative control: two aliases / fine-tunes of one base family MUST
  be rejected as non-independent (the outgoing choice-9 pair is two
  Qwen2.5-Coder 7B artifacts).

Architecture name alone is insufficient proof of independence.  Track the
original pretraining house (lineage_id) separately from Ollama ``family``
strings and from Factory harness independence.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Iterable, Mapping, Sequence


class SameFamilyError(ValueError):
    """Raised when a proposed team reuses one training lineage in two seats."""

    def __init__(
        self,
        message: str,
        *,
        lineage_id: str | None = None,
        members: tuple[str, ...] = (),
        collision: tuple[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.lineage_id = lineage_id
        self.members = members
        self.collision = collision


@dataclass(frozen=True)
class FamilyIdentity:
    """One original pretraining house / training lineage."""

    lineage_id: str
    display_name: str
    publisher: str
    notes: str = ""


@dataclass(frozen=True)
class ArtifactLineage:
    """One concrete artifact (or alias pattern) bound to a training lineage.

    ``license`` stays unknown until model cards are fetched; scaffold only.
    """

    key: str
    tag: str
    lineage_id: str
    series: str
    role_class: str  # "7b" | "small" | "other"
    base_model: str
    qualified_member: bool = False
    license: str = "unknown_until_card_fetched"
    alias_tags: tuple[str, ...] = ()
    notes: str = ""


# Canonical pretraining houses used for independence checks.
FAMILIES: dict[str, FamilyIdentity] = {
    "alibaba-qwen": FamilyIdentity(
        lineage_id="alibaba-qwen",
        display_name="Alibaba Qwen",
        publisher="Alibaba / Qwen",
        notes=(
            "Covers Qwen2.5-Coder, Qwen3, Qwen3.5 and honest Qwen finetunes "
            "(e.g. Polaris). Two seats inside this house fail U08/U09/A10."
        ),
    ),
    "mistralai": FamilyIdentity(
        lineage_id="mistralai",
        display_name="Mistral",
        publisher="Mistral AI",
        notes="Candidate second 7B lineage for U08 (Mistral-7B-Instruct-v0.3).",
    ),
    "meta-llama": FamilyIdentity(
        lineage_id="meta-llama",
        display_name="Meta Llama",
        publisher="Meta",
        notes="Llama-3.2 small-team seat (U09).",
    ),
    "google-gemma": FamilyIdentity(
        lineage_id="google-gemma",
        display_name="Google Gemma",
        publisher="Google",
        notes="Gemma-3 small-team seat (U09).",
    ),
    "microsoft-phi": FamilyIdentity(
        lineage_id="microsoft-phi",
        display_name="Microsoft Phi",
        publisher="Microsoft",
        notes="Optional fourth small seat (Phi-3.5-mini-instruct).",
    ),
}


# Declared candidate artifacts for the distinct-family roster (scaffold).
# Keys are stable internal IDs; tags are preferred Ollama pull/library tags.
ARTIFACTS: dict[str, ArtifactLineage] = {
    # --- U08 pair candidates -------------------------------------------------
    "qwen25-coder-7b": ArtifactLineage(
        key="qwen25-coder-7b",
        tag="qwen2.5-coder:7b-instruct-q4_K_M",
        lineage_id="alibaba-qwen",
        series="qwen2.5-coder",
        role_class="7b",
        base_model="Qwen/Qwen2.5-Coder-7B-Instruct",
        qualified_member=True,
        alias_tags=(
            "hf.co/DarkJanissary/Qwen2.5-Coder-7B-Q4_K_M-GGUF:qwen2.5-coder-7b-q4_k_m",
            "hf.co/moinonin/qwen2.5-coder-7b-promex-gguf:merged_model.Q4_K_M",
        ),
        notes=(
            "Existing qualified 7B member. DarkJanissary and moinonin Promex "
            "are same-series aliases/finetunes — A10 negative control pair."
        ),
    ),
    "mistral-7b-instruct-v03": ArtifactLineage(
        key="mistral-7b-instruct-v03",
        tag="mistral:7b-instruct-v0.3-q4_K_M",
        lineage_id="mistralai",
        series="mistral-7b-instruct",
        role_class="7b",
        base_model="mistralai/Mistral-7B-Instruct-v0.3",
        qualified_member=False,
        notes="U08 second-seat candidate. Pulled locally as mistral:7b-instruct-v0.3-q4_K_M; quality/license still unverified.",
    ),
    # --- U09 small-team candidates ------------------------------------------
    "qwen3-4b": ArtifactLineage(
        key="qwen3-4b",
        tag="qwen3:4b",
        lineage_id="alibaba-qwen",
        series="qwen3",
        role_class="small",
        base_model="Qwen/Qwen3-4B",
        qualified_member=False,
        alias_tags=("qwen3.5:4b",),
        notes=(
            "Qwen 3/4B seat. qwen3.5:4b is the same Alibaba-Qwen house — "
            "do not pair it with another Qwen seat for independence credit."
        ),
    ),
    "llama32-3b-instruct": ArtifactLineage(
        key="llama32-3b-instruct",
        tag="llama3.2:3b-instruct-q4_K_M",
        lineage_id="meta-llama",
        series="llama-3.2",
        role_class="small",
        base_model="meta-llama/Llama-3.2-3B-Instruct",
        qualified_member=False,
    ),
    "gemma3-4b-it": ArtifactLineage(
        key="gemma3-4b-it",
        tag="gemma3:4b",
        lineage_id="google-gemma",
        series="gemma-3",
        role_class="small",
        base_model="google/gemma-3-4b-it",
        qualified_member=False,
    ),
    "phi35-mini-instruct": ArtifactLineage(
        key="phi35-mini-instruct",
        tag="phi3.5:3.8b-mini-instruct-q4_K_M",
        lineage_id="microsoft-phi",
        series="phi-3.5-mini",
        role_class="small",
        base_model="microsoft/Phi-3.5-mini-instruct",
        qualified_member=False,
        alias_tags=("phi3.5:3.8b",),
        notes="Optional fourth concurrent seat. Local library tag phi3.5:3.8b is installed; quality/concurrency still unverified.",
    ),
    # --- Known same-family aliases used by A10 / outgoing choice 9 ----------
    "qwen25-coder-7b-darkjanissary": ArtifactLineage(
        key="qwen25-coder-7b-darkjanissary",
        tag="hf.co/DarkJanissary/Qwen2.5-Coder-7B-Q4_K_M-GGUF:qwen2.5-coder-7b-q4_k_m",
        lineage_id="alibaba-qwen",
        series="qwen2.5-coder",
        role_class="7b",
        base_model="Qwen/Qwen2.5-Coder-7B-Instruct",
        qualified_member=False,
        notes="Outgoing choice-9 member A; same lineage as Promex alias.",
    ),
    "qwen25-coder-7b-promex": ArtifactLineage(
        key="qwen25-coder-7b-promex",
        tag="hf.co/moinonin/qwen2.5-coder-7b-promex-gguf:merged_model.Q4_K_M",
        lineage_id="alibaba-qwen",
        series="qwen2.5-coder",
        role_class="7b",
        base_model="Qwen/Qwen2.5-Coder-7B-Instruct",
        qualified_member=False,
        notes="Outgoing choice-9 member B; Qwen2.5-Coder finetune/merge alias.",
    ),
}


# Proposed teams (scaffold identities only — not bound into live catalogs).
PROPOSED_TEAMS: dict[str, tuple[str, ...]] = {
    "u08_two_7b": ("qwen25-coder-7b", "mistral-7b-instruct-v03"),
    "u09_three_small": ("qwen3-4b", "llama32-3b-instruct", "gemma3-4b-it"),
    "u09_four_small": (
        "qwen3-4b",
        "llama32-3b-instruct",
        "gemma3-4b-it",
        "phi35-mini-instruct",
    ),
    # A10 negative control — must always fail reject_same_family.
    "a10_negative_control_qwen25_coder_aliases": (
        "qwen25-coder-7b-darkjanissary",
        "qwen25-coder-7b-promex",
    ),
}


def _norm(value: str) -> str:
    return value.strip().lower()


def _tag_index() -> dict[str, ArtifactLineage]:
    """Map every known tag / key / alias to its artifact record."""
    index: dict[str, ArtifactLineage] = {}
    for art in ARTIFACTS.values():
        index[_norm(art.key)] = art
        index[_norm(art.tag)] = art
        for alias in art.alias_tags:
            index[_norm(alias)] = art
    return index


_TAG_INDEX = _tag_index()


def resolve_artifact(member: str) -> ArtifactLineage | None:
    """Resolve a farm key, Ollama tag, or known alias to an artifact record."""
    return _TAG_INDEX.get(_norm(member))


def resolve_lineage_id(member: str) -> str:
    """Return the training lineage_id for ``member``.

    Raises ``KeyError`` when the member is not in the scaffold registry —
    unknown lineage means independence is unproven (fail closed for checks
    that require a resolved identity).
    """
    art = resolve_artifact(member)
    if art is None:
        raise KeyError(
            f"no lineage record for {member!r}; independence unproven until registered"
        )
    if art.lineage_id not in FAMILIES:
        raise KeyError(f"artifact {member!r} points at unknown lineage {art.lineage_id!r}")
    return art.lineage_id


def family_of(member: str) -> FamilyIdentity:
    """Return the FamilyIdentity record for ``member``."""
    return FAMILIES[resolve_lineage_id(member)]


def reject_same_family(members: Sequence[str]) -> None:
    """Fail closed when any two team members share a training lineage.

    This is the A10 negative-control gate: two Qwen2.5-Coder aliases
    (DarkJanissary library quant and moinonin Promex merge) MUST raise
    ``SameFamilyError``.  Distinct-lineage proposals pass silently.

    Parameters may be internal keys or Ollama tags.
    """
    if len(members) < 2:
        raise ValueError("reject_same_family requires at least two members")

    seen: dict[str, str] = {}
    normalized = tuple(str(m) for m in members)
    for member in normalized:
        lineage_id = resolve_lineage_id(member)
        prior = seen.get(lineage_id)
        if prior is not None:
            family = FAMILIES[lineage_id]
            raise SameFamilyError(
                f"same-family collision on {family.display_name} "
                f"({lineage_id}): {prior!r} and {member!r} are not independent; "
                f"aliases/fine-tunes of one base family fail A10/U08/U09",
                lineage_id=lineage_id,
                members=normalized,
                collision=(prior, member),
            )
        seen[lineage_id] = member


def assert_distinct_family_team(members: Sequence[str]) -> tuple[str, ...]:
    """Validate a team and return the ordered lineage_id tuple on success."""
    reject_same_family(members)
    return tuple(resolve_lineage_id(m) for m in members)


def proposed_team_lineages(team_id: str) -> tuple[str, ...]:
    """Return artifact keys for a named proposed team."""
    try:
        return PROPOSED_TEAMS[team_id]
    except KeyError as exc:
        raise KeyError(f"unknown proposed team {team_id!r}") from exc


def roster_records(
    *,
    installed_tags: Iterable[str] | None = None,
) -> dict[str, object]:
    """Build a JSON-serialisable distinct-family roster snapshot (scaffold).

    Does not pull cards or mutate recipes.  Licenses remain unknown until
    cards are fetched.
    """
    installed = {_norm(t) for t in (installed_tags or ())}

    def status_for(art: ArtifactLineage) -> str:
        tags = (_norm(art.tag), *(_norm(a) for a in art.alias_tags))
        if any(t in installed for t in tags):
            return "installed"
        return "missing"

    candidates = []
    for art in ARTIFACTS.values():
        if art.key.startswith("qwen25-coder-7b-") and art.key != "qwen25-coder-7b":
            # Alias rows are retained for A10; primary candidate list uses the
            # qualified member plus distinct-lineage candidates.
            continue
        candidates.append({
            **asdict(art),
            "family": asdict(FAMILIES[art.lineage_id]),
            "install_status": status_for(art),
            "license": art.license,
        })

    # Always surface the A10 alias pair explicitly.
    a10_pair = [
        {
            **asdict(ARTIFACTS[k]),
            "family": asdict(FAMILIES[ARTIFACTS[k].lineage_id]),
            "install_status": status_for(ARTIFACTS[k]),
        }
        for k in PROPOSED_TEAMS["a10_negative_control_qwen25_coder_aliases"]
    ]

    teams = []
    for team_id, keys in PROPOSED_TEAMS.items():
        arts = [ARTIFACTS[k] for k in keys]
        try:
            reject_same_family(keys)
            independence = "distinct"
            independence_error = None
        except SameFamilyError as exc:
            independence = "rejected_same_family"
            independence_error = str(exc)
        teams.append({
            "team_id": team_id,
            "member_keys": list(keys),
            "member_tags": [a.tag for a in arts],
            "lineage_ids": [a.lineage_id for a in arts],
            "install_statuses": [status_for(a) for a in arts],
            "independence": independence,
            "independence_error": independence_error,
            "licenses": [a.license for a in arts],
            "live_recipe_bound": False,
            "notes": (
                "Scaffold only — not bound into farm.recipes, operating profiles, "
                "or saved defaults."
            ),
        })

    return {
        "schema": "jarvis/distinct-family-roster/v1",
        "scaffold_only": True,
        "live_recipe_mutation": False,
        "license_policy": "unknown_until_card_fetched",
        "families": {k: asdict(v) for k, v in FAMILIES.items()},
        "candidates": candidates,
        "a10_negative_control": {
            "requirement": "A10",
            "description": (
                "Two aliases of one base family must be rejected as non-independent."
            ),
            "pair": a10_pair,
            "expected": "reject_same_family raises SameFamilyError",
        },
        "proposed_teams": teams,
        "jarvis_requirements": ["U08", "U09", "U10", "U24"],
        "acceptance_ids": ["A08", "A09", "A10", "A34"],
    }


def families_as_dicts() -> Mapping[str, dict]:
    return {k: asdict(v) for k, v in FAMILIES.items()}
