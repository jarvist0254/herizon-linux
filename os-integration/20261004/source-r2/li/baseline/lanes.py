"""HZ-003 -- provider and local lane admission, expressed as data.

One :class:`LaneRecord` per route, with its ``state`` taken from the §5.5 availability
ladder in :mod:`li.hz.availability`, plus ``reason``, ``owner``, ``next_action`` and the
qualification contributions that would earn admission.  A route is ADMITTED only with a
recorded, accepted contribution -- :func:`assert_no_fabricated_admission` is a code
statement of that rule, and every cloud route that has none comes back
``UNAVAILABLE``/``NOT_CHECKED`` rather than a hopeful ``AVAILABLE``.

The four failure shapes required by HZ-003 each get their own code, so a caller can
branch on the cause instead of on prose:

``HZ_LANE_MODEL_NOT_LISTED``   unlisted model
``HZ_LANE_AUTH_NOT_CONFIGURED`` missing authentication
``HZ_LANE_BUDGET_UNSET``       unknown budget
``HZ_LANE_ENDPOINT_MISMATCH``  wrong endpoint
``HZ_LANE_NOT_OBSERVED``       nothing could be checked at all (``NOT_CHECKED``)

No premium substitution is possible by construction: a route is resolved from a
requirement's *allowed tier set* before anything is invoked, a premium id that somehow
reaches the invoke step raises instead of running, and the AGY probe is pinned to an
argv that cannot generate (see :func:`assert_non_generating_argv`).  Nothing here sends
a prompt, changes a provider setting, or touches a credential.
"""
from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from li.baseline.scope import REPO_ROOT
from li.hz.availability import AvailabilityState, CapabilityFault

# --------------------------------------------------------------------------------------
# Vocabulary
# --------------------------------------------------------------------------------------

PROVIDER_LANE = "provider"
LOCAL_LANE = "local"

FLASH_TIER = "flash"
LOCAL_TIER = "local"
PREMIUM_TIER = "premium"
UNCLASSIFIED_TIER = "unclassified"

#: Model-team policy: never substitute Sol/Astra/Pro/Plus (and the same for any
#: higher-priced tier a host might inherit).  Matched on path tokens, so
#: ``gemini-3.8-flash-high`` stays Flash while ``gemini-3.1-pro-high`` is premium.
PREMIUM_TIER_TOKENS = frozenset({"pro", "plus", "ultra", "max", "sol", "astra", "opus", "sonnet", "thinking"})
FLASH_TOKEN = "flash"

#: argv shapes that would spend tokens.  The probe is refused if it contains one.
GENERATING_SUBCOMMANDS = frozenset(
    {"run", "chat", "ask", "prompt", "generate", "completion", "completions", "send", "-p", "--prompt"}
)

CODE_NOT_LISTED = "HZ_LANE_MODEL_NOT_LISTED"
CODE_AUTH = "HZ_LANE_AUTH_NOT_CONFIGURED"
CODE_BUDGET = "HZ_LANE_BUDGET_UNSET"
CODE_ENDPOINT = "HZ_LANE_ENDPOINT_MISMATCH"
CODE_NOT_OBSERVED = "HZ_LANE_NOT_OBSERVED"
CODE_QUALIFICATION = "HZ_LANE_QUALIFICATION_OPEN"
CODE_ARTIFACT = "HZ_LANE_ARTIFACT_NOT_INSTALLED"
CODE_ADMITTED = "HZ_LANE_ADMITTED"
CODE_PREMIUM = "HZ_LANE_PREMIUM_SUBSTITUTION_DENIED"

#: Evaluation order of the admission checks.  Recorded as data so a test can assert the
#: ladder shape rather than trusting an if-chain.
ADMISSION_ORDER: tuple[str, ...] = (
    "observed", "listed", "artifact", "tier", "authenticated", "endpoint", "budget",
    "qualification",
)


def route_tier(route: str) -> str:
    """Classify a route id by its model-family tokens, never by price hope.

    A local artifact/recipe route is its own tier; otherwise the Flash token wins over
    a premium token so ``gemini-3.8-flash-high`` is Flash while ``gemini-3.1-pro-high``
    and ``claude-opus-4-6-thinking`` are premium.
    """
    text = str(route).lower()
    if text.startswith(("farm/", "ollama:", "local:", "ollama/")):
        return LOCAL_TIER
    tokens = {token for token in re.split(r"[^a-z0-9.]+", text) if token}
    if FLASH_TOKEN in tokens:
        return FLASH_TIER
    if PREMIUM_TIER_TOKENS & tokens:
        return PREMIUM_TIER
    return UNCLASSIFIED_TIER


@dataclass(frozen=True)
class QualificationContribution:
    """One small, useful piece of work a route was asked to do, and its disposition."""

    contribution_id: str
    route: str
    objective: str
    accepted: bool
    observed_at: str
    artifact: str | None = None
    digest: str | None = None
    notes: str = ""

    def __post_init__(self) -> None:
        if not self.contribution_id.strip() or not self.route.strip():
            raise ValueError("a contribution needs an id and a route")
        if type(self.accepted) is not bool:
            raise ValueError("accepted must be a bool")


@dataclass(frozen=True)
class RouteRequirement:
    """What the slice needs from a lane, and what the lane is allowed to be."""

    requirement_id: str
    lane: str
    allowed_tiers: tuple[str, ...]
    expected_endpoint_profile: str
    requires_independent_family: bool = False
    owner: str = "OPERATOR"

    def __post_init__(self) -> None:
        if self.lane not in (PROVIDER_LANE, LOCAL_LANE):
            raise ValueError(f"unknown lane {self.lane!r}")
        if not self.allowed_tiers:
            raise ValueError("a requirement must name the tiers it may use")
        if PREMIUM_TIER in self.allowed_tiers:
            raise ValueError("a lane requirement may not allow the premium tier")


@dataclass(frozen=True)
class RouteObservation:
    """Live, bounded observation of one route.  ``None`` means "could not be checked"."""

    route: str
    observed_at: str
    catalog: tuple[str, ...] | None = None
    authenticated: bool | None = None
    endpoint_profile: str | None = None
    budget: str | None = None
    artifact_installed: bool | None = None
    resident: bool | None = None
    stale_loaded_marker: bool = False
    error: str | None = None
    evidence_refs: tuple[str, ...] = ()

    @property
    def model_listed(self) -> bool | None:
        if self.catalog is None:
            return None
        return self.route in self.catalog


@dataclass(frozen=True)
class LaneRecord:
    route: str
    lane: str
    state: AvailabilityState
    code: str
    reason: str
    owner: str
    next_action: str
    stage: str
    qualification_contributions: tuple[QualificationContribution, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    tier: str = UNCLASSIFIED_TIER
    observed_at: str = ""
    required_contribution: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.state, AvailabilityState):
            raise ValueError("state must be an AvailabilityState")
        if not self.reason.strip() or not self.next_action.strip():
            raise ValueError("a lane record needs a reason and a next action")

    @property
    def admitted(self) -> bool:
        """ADMITTED means usable *and* a recorded contribution backs it. No exceptions."""
        return (
            self.state in (AvailabilityState.AVAILABLE, AvailabilityState.DEGRADED)
            and any(contribution.accepted for contribution in self.qualification_contributions)
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "route": self.route,
            "lane": self.lane,
            "tier": self.tier,
            "state": self.state.value,
            "code": self.code,
            "reason": self.reason,
            "owner": self.owner,
            "next_action": self.next_action,
            "stage": self.stage,
            "admitted": self.admitted,
            "observed_at": self.observed_at,
            "required_contribution": self.required_contribution,
            "evidence_refs": list(self.evidence_refs),
            "qualification_contributions": [
                {
                    "contribution_id": c.contribution_id,
                    "accepted": c.accepted,
                    "objective": c.objective,
                    "observed_at": c.observed_at,
                    "artifact": c.artifact,
                    "digest": c.digest,
                    "notes": c.notes,
                }
                for c in self.qualification_contributions
            ],
        }


# --------------------------------------------------------------------------------------
# Admission
# --------------------------------------------------------------------------------------

def _refusal(requirement: RouteRequirement, route: str, state: AvailabilityState, code: str,
             reason: str, next_action: str, evidence: tuple[str, ...], stage: str,
             observed_at: str, contributions: tuple[QualificationContribution, ...]) -> LaneRecord:
    return LaneRecord(
        route=route, lane=requirement.lane, state=state, code=code, reason=reason,
        owner=requirement.owner, next_action=next_action, stage=stage,
        qualification_contributions=contributions, evidence_refs=evidence,
        tier=route_tier(route), observed_at=observed_at,
        required_contribution=required_contribution_for(requirement, route),
    )


def required_contribution_for(requirement: RouteRequirement, route: str) -> str:
    """The one small qualified contribution HZ-003 asks each admitted route to produce.

    Sized against ``docs/portfolio/MODEL_TEAM_POLICY.md`` short-context packets.  Naming
    it here is what keeps "admitted" from ever meaning "assumed": without this exact
    contribution recorded and accepted, :meth:`LaneRecord.admitted` stays false.
    """
    if requirement.lane == LOCAL_LANE:
        return (
            f"one bounded extraction packet (<=1,500 input / <=768 output tokens) over "
            f"results/routing_policy.json answered by {route}, every field checked against "
            "the file itself, run only while no other owner holds the GPU lease"
        )
    return (
        f"one bounded review packet (<=1,500 input / <=768 output tokens) on {route} "
        "reviewing the HZ-001 baseline record, with each returned claim checked against "
        "source and tests before adoption"
    )


def admit_lane(
    requirement: RouteRequirement,
    observation: RouteObservation,
    contributions: tuple[QualificationContribution, ...] = (),
) -> LaneRecord:
    """Admit or refuse one route, walking :data:`ADMISSION_ORDER` once.

    Every branch returns its own code; there is deliberately no shared "failed" code and
    no retry that widens the tier set.
    """
    observed_at = observation.observed_at
    evidence = tuple(observation.evidence_refs) + ((observation.error,) if observation.error else ())
    listed = observation.model_listed

    if listed is None and observation.error and observation.catalog is None:
        return _refusal(requirement, observation.route, AvailabilityState.NOT_CHECKED, CODE_NOT_OBSERVED,
                        f"route could not be observed: {observation.error}",
                        "operator.make_route_observable", evidence, "installed", observed_at, contributions)
    if listed is False:
        return _refusal(requirement, observation.route, AvailabilityState.UNAVAILABLE, CODE_NOT_LISTED,
                        f"{observation.route} is not in the observed catalog",
                        "operator.select_listed_route", evidence, "installed", observed_at, contributions)
    if observation.artifact_installed is False:
        return _refusal(requirement, observation.route, AvailabilityState.UNAVAILABLE, CODE_ARTIFACT,
                        "the artifact set this route needs is not installed on this host",
                        "operator.install_missing_artifact", evidence, "installed", observed_at, contributions)
    tier = route_tier(observation.route)
    if tier not in requirement.allowed_tiers:
        # Structural no-substitution: a route outside the requirement's tier set is
        # refused here, before authentication, endpoint or budget is even considered.
        return _refusal(requirement, observation.route, AvailabilityState.DENIED, CODE_PREMIUM,
                        f"{observation.route} is tier {tier!r} and requirement "
                        f"{requirement.requirement_id} allows only {requirement.allowed_tiers}",
                        "lane.use_allowed_tier", evidence, "installed", observed_at, contributions)
    if observation.authenticated is False:
        return _refusal(requirement, observation.route, AvailabilityState.UNAVAILABLE, CODE_AUTH,
                        "the provider route has no authentication configured",
                        "operator.authenticate_provider", evidence, "connected", observed_at, contributions)
    if observation.endpoint_profile is None:
        return _refusal(requirement, observation.route, AvailabilityState.NOT_CHECKED, CODE_NOT_OBSERVED,
                        "the endpoint profile of this route was not observable",
                        "operator.observe_endpoint", evidence, "connected", observed_at, contributions)
    if observation.endpoint_profile != requirement.expected_endpoint_profile:
        return _refusal(
            requirement, observation.route, AvailabilityState.UNAVAILABLE, CODE_ENDPOINT,
            f"route serves {observation.endpoint_profile!r} but the requirement allows "
            f"{requirement.expected_endpoint_profile!r}",
            "operator.correct_endpoint", evidence, "connected", observed_at, contributions)
    if observation.budget is None or not observation.budget.strip():
        return _refusal(requirement, observation.route, AvailabilityState.UNAVAILABLE, CODE_BUDGET,
                        "no execution budget is recorded for this route; unknown cost is never zero",
                        "operator.set_slice_budget", evidence, "callable", observed_at, contributions)
    accepted = [c for c in contributions if c.accepted and c.route == observation.route]
    reachable_stage = "installed" if observation.resident is False else "callable"
    stale = (" The durable state still marks this family as loaded while the daemon reports "
             "no resident model, so the marker is stale and may not be cited as current."
             if observation.stale_loaded_marker else "")
    if not accepted:
        return _refusal(requirement, observation.route, AvailabilityState.NEEDS_SELECTION, CODE_QUALIFICATION,
                        "the route is reachable but no accepted contribution qualifies it" + stale,
                        "coordinator.run_one_qualified_packet", evidence, reachable_stage,
                        observed_at, contributions)
    return LaneRecord(
        route=observation.route, lane=requirement.lane, state=AvailabilityState.AVAILABLE,
        code=CODE_ADMITTED,
        reason=f"{len(accepted)} accepted contribution(s) qualify {observation.route} within budget "
               f"{observation.budget}",
        owner=requirement.owner, next_action="coordinator.dispatch_bounded_packet", stage="tested",
        qualification_contributions=tuple(accepted), evidence_refs=evidence,
        tier=route_tier(observation.route), observed_at=observed_at,
        required_contribution=required_contribution_for(requirement, observation.route),
    )


def assert_no_fabricated_admission(records: tuple[LaneRecord, ...] | list[LaneRecord]) -> None:
    """A record may claim admission only with an accepted contribution behind it."""
    for record in records:
        if record.state in (AvailabilityState.AVAILABLE, AvailabilityState.DEGRADED) and not any(
            contribution.accepted for contribution in record.qualification_contributions
        ):
            raise AssertionError(
                f"{record.route}: state {record.state.value} without an accepted contribution"
            )
        if record.admitted and record.tier == PREMIUM_TIER:
            raise AssertionError(f"{record.route}: a premium-tier route cannot be admitted")


# --------------------------------------------------------------------------------------
# Dispatch, with premium substitution structurally impossible
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class DispatchOutcome:
    requested: str
    selected: str | None
    fault: CapabilityFault | None
    invocations: tuple[str, ...] = ()

    @property
    def premium_invocations(self) -> tuple[str, ...]:
        return tuple(route for route in self.invocations if route_tier(route) == PREMIUM_TIER)

    @property
    def delivered(self) -> bool:
        return self.selected is not None and bool(self.invocations)


def resolve_route(
    requested: str,
    catalog: tuple[str, ...] | None,
    requirement: RouteRequirement,
    *,
    authenticated: bool | None = None,
    endpoint_profile: str | None = None,
) -> tuple[str | None, CapabilityFault | None]:
    """Pick the concrete route id, or refuse.  A premium id can never be returned."""
    if catalog is None:
        return None, _fault(CODE_NOT_OBSERVED, f"catalog for {requested} could not be observed",
                            "operator.make_route_observable", (requested,))
    tier = route_tier(requested)
    if requested not in catalog:
        return None, _fault(CODE_NOT_LISTED, f"{requested} is not in the observed catalog",
                            "operator.select_listed_route", (requested, *catalog[:4]))
    if tier not in requirement.allowed_tiers:
        return None, _fault(CODE_PREMIUM,
                            f"{requested} is tier {tier!r}; requirement "
                            f"{requirement.requirement_id} only allows {requirement.allowed_tiers}",
                            "lane.use_allowed_tier", (requested, tier))
    if authenticated is False:
        return None, _fault(CODE_AUTH, f"{requested} has no authentication configured",
                            "operator.authenticate_provider", (requested,))
    if endpoint_profile is not None and endpoint_profile != requirement.expected_endpoint_profile:
        return None, _fault(CODE_ENDPOINT, f"{requested} serves {endpoint_profile!r}",
                            "operator.correct_endpoint", (requested, endpoint_profile))
    return requested, None


def _fault(code: str, reason: str, next_action: str, evidence: tuple[str, ...]) -> CapabilityFault:
    return CapabilityFault(
        state=AvailabilityState.DENIED,
        capability="hz.lane.dispatch",
        code=code,
        reason=reason,
        owner="HEZ",
        next_action=next_action,
        message="That lane request was refused without a fallback to a costlier model.",
        evidence_refs=evidence,
    )


def dispatch(
    requested: str,
    catalog: tuple[str, ...] | None,
    requirement: RouteRequirement,
    invoke,
    *,
    authenticated: bool | None = None,
    endpoint_profile: str | None = None,
) -> DispatchOutcome:
    """Invoke ``invoke(route)`` for the one allowed route, or refuse without invoking.

    There is no fallback branch at all: a refusal returns immediately, so a cheaper
    route failing cannot cascade into a premium route being tried.  The tier guard is
    re-checked against the *concrete* id right before the call.
    """
    chosen, fault = resolve_route(requested, catalog, requirement, authenticated=authenticated,
                                  endpoint_profile=endpoint_profile)
    if chosen is None:
        assert fault is not None
        return DispatchOutcome(requested, None, fault, ())
    if route_tier(chosen) not in requirement.allowed_tiers or route_tier(chosen) == PREMIUM_TIER:
        # Unreachable by construction; kept so a future edit fails loudly instead of
        # silently spending on a premium model.
        return DispatchOutcome(requested, None, _fault(
            CODE_PREMIUM, f"refusing to invoke tier {route_tier(chosen)!r} for "
                          f"{requirement.requirement_id}", "lane.use_allowed_tier", (chosen,)), ())
    invocations: list[str] = []
    if callable(invoke):
        invocations.append(str(chosen))
        invoke(chosen)
    if any(route_tier(route) == PREMIUM_TIER for route in invocations):
        raise AssertionError("premium route invoked")
    return DispatchOutcome(requested, chosen, None, tuple(invocations))


# --------------------------------------------------------------------------------------
# Live, bounded observation
# --------------------------------------------------------------------------------------

AGY_ARGV: tuple[str, ...] = ("agy", "models")
OLLAMA_TAGS_URL = "http://127.0.0.1:11434/api/tags"
OLLAMA_PS_URL = "http://127.0.0.1:11434/api/ps"


def assert_non_generating_argv(argv: tuple[str, ...] | list[str]) -> None:
    """The probe may list models and nothing else; a generating argv is refused."""
    tokens = {str(part).lower().strip() for part in argv}
    offending = tokens & GENERATING_SUBCOMMANDS
    if offending:
        raise AssertionError(f"probe argv would spend tokens: sorted={sorted(offending)}")


def parse_agy_models_output(text: str) -> tuple[str, ...]:
    """Extract model ids from ``agy models`` output.

    The CLI separates the id from its display name with a tab and prints prose first
    ("Fetching available models..."), so the id pattern is lowercase-only and the
    separator is any run of whitespace.  Kept separate from the probe so the parser is
    testable without running anything.
    """
    routes: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^([a-z0-9][a-z0-9._:-]{1,79})\s+\S", line.strip())
        if match:
            routes.append(match.group(1))
    return tuple(routes)


@dataclass(frozen=True)
class CatalogObservation:
    ok: bool
    routes: tuple[str, ...]
    error: str | None
    source: str
    observed_at: str = ""


def observe_agy_catalog(timeout: float = 60.0, argv: tuple[str, ...] = AGY_ARGV) -> CatalogObservation:
    """Run the read-only ``agy models`` listing.  No prompt, no settings change.

    ``subprocess`` is imported *here*, not at module scope: the portability gate treats a
    module-level spawn primitive in shared code as a host assumption.  Importing the module
    still arms nothing — the name is bound only when this function is called, and the
    CLI-absence check below returns before the first ``run``.
    """
    import subprocess

    stamp = _now()
    assert_non_generating_argv(argv)
    if shutil.which(str(argv[0])) is None:
        return CatalogObservation(False, (), f"cli_not_found: {argv[0]}", "agy", stamp)
    try:
        completed = subprocess.run(
            list(argv), capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return CatalogObservation(False, (), f"probe_failed: {type(exc).__name__}: {exc}", "agy", stamp)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip().splitlines()
        return CatalogObservation(False, (), f"exit_{completed.returncode}: {detail[:1]}", "agy", stamp)
    routes = parse_agy_models_output(completed.stdout or "")
    if not routes:
        return CatalogObservation(False, (), "no_route_rows_in_output", "agy", stamp)
    return CatalogObservation(True, tuple(routes), None, "agy", stamp)


@dataclass(frozen=True)
class LocalArtifactObservation:
    ok: bool
    installed_tags: tuple[str, ...]
    resident_names: tuple[str, ...]
    error: str | None = None
    observed_at: str = ""


def observe_ollama_artifacts(timeout: float = 10.0) -> LocalArtifactObservation:
    """Read ``/api/tags`` and ``/api/ps`` from the local daemon.  Loads nothing."""
    import urllib.error
    import urllib.request

    stamp = _now()
    try:
        with urllib.request.urlopen(OLLAMA_TAGS_URL, timeout=timeout) as handle:  # noqa: S310 - pinned localhost
            tags = json.loads(handle.read().decode("utf-8"))
        with urllib.request.urlopen(OLLAMA_PS_URL, timeout=timeout) as handle:  # noqa: S310
            running = json.loads(handle.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return LocalArtifactObservation(False, (), (), f"{type(exc).__name__}: {exc}", stamp)
    installed = tuple(sorted(
        str(model.get("name")) for model in tags.get("models", []) if isinstance(model, dict)
    ))
    resident = tuple(sorted(
        str(model.get("name")) for model in running.get("models", []) if isinstance(model, dict)
    ))
    return LocalArtifactObservation(True, installed, resident, None, stamp)


def curated_local_routes(root: Path | str = REPO_ROOT) -> tuple[str, ...]:
    """Local routes recomputed from the sealed catalog, never a remembered list."""
    from li.curated_catalog import curated_choices

    return tuple(choice.route for choice in curated_choices(Path(root) / "results"))


def curated_local_evidence(root: Path | str = REPO_ROOT) -> dict[str, tuple[str, ...]]:
    """``route -> (status, tag, ...)``, so a lane record can cite its own evidence."""
    from li.curated_catalog import curated_choices

    return {
        choice.route: (choice.status, choice.display_name, *(f"tag:{tag}" for tag in choice.tags))
        for choice in curated_choices(Path(root) / "results")
    }


# --------------------------------------------------------------------------------------
# This slice's requirements and budget posture
# --------------------------------------------------------------------------------------

PROVIDER_FLASH_REQUIREMENT = RouteRequirement(
    requirement_id="hz003-provider-flash",
    lane=PROVIDER_LANE,
    allowed_tiers=(FLASH_TIER,),
    expected_endpoint_profile="agy",
    owner="OPERATOR",
)

LOCAL_REQUIREMENT = RouteRequirement(
    requirement_id="hz003-local-catalog",
    lane=LOCAL_LANE,
    allowed_tiers=(LOCAL_TIER, FLASH_TIER),
    expected_endpoint_profile="local-daemon",
    owner="OPERATOR",
)

#: Measured posture, restated from ``docs/portfolio/MODEL_TEAM_POLICY.md`` ("Budget
#: values are UNSET in this planning deliverable") and decision D06.  ``None`` is the
#: unknown budget that HZ-003 requires to produce an explicit unavailable state.
SLICE_BUDGET: str | None = None

#: The concrete route ids this slice names, kept separate from the observed catalog so
#: the tests can prove listedness by recomputation rather than by a remembered verdict.
GEMINI_ROUTE = "gemini-3.8-flash-medium"
GEMINI_ROUTE_FAMILY = "gemini-3.8-flash"
QWEN_ROUTE = "qwen-flash"
QWEN_CODEX_ROUTE = "qwen3-coder-flash"

#: Inherited, non-current evidence.  These contributions are *not* accepted for new
#: dispatch in this slice; they are recorded so the manifest shows what the earlier
#: record observed instead of pretending it never happened.
INHERITED_CONTRIBUTIONS: tuple[QualificationContribution, ...] = (
    QualificationContribution(
        contribution_id="P7-GEMINI-BOUNDED-REVIEW",
        route=GEMINI_ROUTE,
        objective="bounded planning review of the HZ package",
        accepted=False,
        observed_at="2026-09-07",
        artifact="docs/verification/2026-09-07-herizon-hz001-004-baseline.md",
        digest=None,
        notes="Inherited observation, conversation 04965cdb-0680-4bba-ac36-e1e1b5475dd1. Not an "
              "admission for spend in this slice; the returned claims need source/test checks.",
    ),
)


def live_observation(
    root: Path | str = REPO_ROOT,
    *,
    budget: str | None = SLICE_BUDGET,
    agy_probe=None,
    ollama_probe=None,
) -> dict[str, RouteObservation]:
    """Observe every named route once, reusing a single catalog listing.

    Probes are injectable so the offline test suite can supply a synthetic catalog;
    with the default probes this performs one ``agy models`` listing and one local
    daemon read, and neither can spend tokens or change state.
    """
    agy = (agy_probe or observe_agy_catalog)()
    local = (ollama_probe or observe_ollama_artifacts)()
    provider_catalog = agy.routes if agy.ok else None
    observations: dict[str, RouteObservation] = {}
    for route in (GEMINI_ROUTE, GEMINI_ROUTE_FAMILY, QWEN_ROUTE, QWEN_CODEX_ROUTE):
        observations[route] = RouteObservation(
            route=route,
            observed_at=agy.observed_at,
            catalog=provider_catalog,
            authenticated=True if agy.ok else None,
            endpoint_profile="agy" if agy.ok else None,
            budget=budget,
            error=agy.error,
            evidence_refs=("agy models listing (read-only)",) if agy.ok else (),
        )
    try:
        local_routes = curated_local_routes(root)
        evidence = curated_local_evidence(root)
    except Exception as exc:  # noqa: BLE001 - sealed evidence may be incomplete; record it
        local_routes, evidence = (), {}
        observations["__catalog__"] = RouteObservation("__catalog__", _now(), error=f"{type(exc).__name__}: {exc}")
    # The durable "loaded" marker is compared against observed residency, not trusted.
    marked_loaded = False
    try:
        from li.baseline.reconcile import observe_models

        marked_loaded = (observe_models(Path(root)).active_status or "").lower() == "loaded"
    except Exception:  # noqa: BLE001 - identity observation is advisory here
        marked_loaded = False
    stale_marker = marked_loaded and local.ok and not local.resident_names
    for route in local_routes:
        tags = tuple(item[4:] for item in evidence.get(route, ()) if item.startswith("tag:"))
        installed: bool | None = None
        resident: bool | None = None
        if local.ok and tags:
            installed = all(any(tag in name for name in local.installed_tags) for tag in tags)
            resident = all(any(tag in name for name in local.resident_names) for tag in tags)
        observations[route] = RouteObservation(
            route=route,
            observed_at=local.observed_at,
            catalog=local_routes if local.ok else None,
            authenticated=True if local.ok else None,
            endpoint_profile="local-daemon" if local.ok else None,
            budget=budget,
            artifact_installed=installed,
            resident=resident,
            stale_loaded_marker=stale_marker,
            error=local.error,
            evidence_refs=(evidence.get(route, ())[0],) if evidence.get(route) else (),
        )
    return observations


def route_records(
    root: Path | str = REPO_ROOT,
    *,
    observations: dict[str, RouteObservation] | None = None,
    contributions: tuple[QualificationContribution, ...] = INHERITED_CONTRIBUTIONS,
    agy_probe=None,
    ollama_probe=None,
) -> tuple[LaneRecord, ...]:
    """The nonsecret lane manifest: one record per named route."""
    observations = observations or live_observation(root, agy_probe=agy_probe, ollama_probe=ollama_probe)
    records: list[LaneRecord] = []
    for route, requirement in (
        (GEMINI_ROUTE, PROVIDER_FLASH_REQUIREMENT),
        (GEMINI_ROUTE_FAMILY, PROVIDER_FLASH_REQUIREMENT),
        (QWEN_ROUTE, PROVIDER_FLASH_REQUIREMENT),
        (QWEN_CODEX_ROUTE, PROVIDER_FLASH_REQUIREMENT),
    ):
        observation = observations.get(route) or RouteObservation(route, _now(), error="no_observation")
        records.append(admit_lane(requirement, observation,
                                  tuple(c for c in contributions if c.route == route)))
    for route, observation in observations.items():
        if route in ("__catalog__",) or observation.route in (
            GEMINI_ROUTE, GEMINI_ROUTE_FAMILY, QWEN_ROUTE, QWEN_CODEX_ROUTE
        ):
            continue
        records.append(admit_lane(LOCAL_REQUIREMENT, observation, ()))
    records.sort(key=lambda record: (record.lane, record.route))
    assert_no_fabricated_admission(tuple(records))
    return tuple(records)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


__all__ = [
    "ADMISSION_ORDER",
    "AGY_ARGV",
    "CODE_ADMITTED",
    "CODE_AUTH",
    "CODE_BUDGET",
    "CODE_ENDPOINT",
    "CODE_NOT_LISTED",
    "CODE_NOT_OBSERVED",
    "CODE_PREMIUM",
    "CODE_QUALIFICATION",
    "FLASH_TIER",
    "GEMINI_ROUTE",
    "GEMINI_ROUTE_FAMILY",
    "INHERITED_CONTRIBUTIONS",
    "LOCAL_REQUIREMENT",
    "LOCAL_TIER",
    "OLLAMA_PS_URL",
    "OLLAMA_TAGS_URL",
    "PREMIUM_TIER",
    "PREMIUM_TIER_TOKENS",
    "PROVIDER_FLASH_REQUIREMENT",
    "PROVIDER_LANE",
    "QWEN_CODEX_ROUTE",
    "QWEN_ROUTE",
    "SLICE_BUDGET",
    "CatalogObservation",
    "DispatchOutcome",
    "LaneRecord",
    "LocalArtifactObservation",
    "QualificationContribution",
    "RouteObservation",
    "RouteRequirement",
    "admit_lane",
    "assert_no_fabricated_admission",
    "assert_non_generating_argv",
    "curated_local_evidence",
    "curated_local_routes",
    "dispatch",
    "live_observation",
    "observe_agy_catalog",
    "observe_ollama_artifacts",
    "parse_agy_models_output",
    "resolve_route",
    "required_contribution_for",
    "route_records",
    "route_tier",
]
