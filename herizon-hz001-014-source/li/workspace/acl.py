"""Access scope enforced *before* ranking — ARCHITECTURE.md §7, §4.1; HZ-062.

ARCHITECTURE §7: *"Retrieval enforces the caller's access scope before ranking."*
§6 (governed heads) says the same thing of the evidence retriever head: *"ACL filtering
precedes model retrieval."*

That ordering is the whole module.  :meth:`AclScope.partition` is the only route from
candidates to ranking, and it never returns a denied candidate -- not as a hit, not as a
score input, not as a name.  A denied namespace is therefore not "ranked last": it is
never looked at, which is what lets a refusal be *counted* (``denied_by``) without being
*identified* (naming which path was denied would itself disclose the namespace).

Defence in depth, in the order the gate applies them:

1. **facet** not granted to this scope -> DENIED;
2. record **classification** ``secret`` -> DENIED unless the scope explicitly carries it;
3. a **denied namespace** anywhere in the record's root-relative components -> DENIED;
4. no **granted root** covering the reference -> DENIED (default-deny, like
   ``li/capabilities/broker.py``);
5. otherwise PERMITTED.

Step 3/4 also run *inside* the backends through :meth:`AclScope.may_read`, so a denied
namespace is never opened, not merely never returned -- ``tests/hz/test_semantic_workspace
.py`` proves that with a reader spy.

OS-neutral (§13 #12): namespaces and grants are compared as casefolded *components* of a
:class:`~li.workspace.contract.Ref`, so ``Vault``, ``vault`` and a Windows-style spelling
of the same folder all decide identically.  Nothing here knows what a drive letter is.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Iterable

from li.hz.availability import AvailabilityState, CapabilityFault
from li.workspace.contract import (
    _ROOT_ID_RE,
    FACETS,
    FACET_SET,
    Candidate,
    Ref,
    WorkspaceContractError,
    normalize_target,
    parse_ref,
)

CAPABILITY = "workspace.search"

CODE_FACET_DENIED = "HZ_WORKSPACE_FACET_DENIED"
CODE_CLASSIFICATION_DENIED = "HZ_WORKSPACE_CLASSIFICATION_DENIED"
CODE_NAMESPACE_DENIED = "HZ_WORKSPACE_NAMESPACE_DENIED"
CODE_OUT_OF_SCOPE = "HZ_WORKSPACE_TARGET_OUT_OF_SCOPE"
CODE_UNRESOLVED_REF = "HZ_WORKSPACE_REF_UNRESOLVED"

#: Default-deny marker for an empty scope (kept separate so a caller can tell "you were
#: granted nothing" from "this particular path was refused").
CODE_NO_GRANTS = "HZ_WORKSPACE_NO_GRANTS"

REDACTION = "[redacted]"

#: Name-level secret markers.  The same rule is already enforced twice in the inherited
#: baseline -- ``li/local_retrieval.py::_eligible`` refuses a path whose *name* contains
#: ``token``/``secret``/``password``/``credential``/``private_key`` or is ``.env*``, and
#: ``li/file_operations.py::FileOperationService._protected`` keeps a matching list -- so
#: this is a citation of the existing rule, not a new invention.  It is used for the
#: record-shaped facets (settings keys), where a *path* rule does not apply.
SECRET_NAME_HINTS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "token",
    "credential",
    "apikey",
    "api_key",
    "private_key",
    "connectionstring",
    "connection_string",
    ".env",
)


def secret_named(text: str) -> bool:
    """Is this *name* (a file name, a settings key) secret-bearing?"""
    folded = str(text).casefold().replace(" ", "_")
    return any(hint in folded for hint in SECRET_NAME_HINTS)



class Access(str, Enum):
    PERMITTED = "permitted"
    DENIED = "denied"
    UNREADABLE = "unreadable"
    SKIPPED = "skipped"


#: The two non-permitted outcomes a backend may report about an entry it looked at but
#: could not use (§5.4 -- these are counted, never folded into "nothing found").
REPORTED_ACCESS: tuple[str, ...] = (
    Access.PERMITTED.value,
    Access.DENIED.value,
    Access.UNREADABLE.value,
    Access.SKIPPED.value,
)


def _namespace_parts(pattern: str) -> tuple[str, ...]:
    """A namespace pattern is a casefolded component sequence (``vault``, ``a/b``)."""
    if not isinstance(pattern, str) or not pattern.strip():
        raise WorkspaceContractError("namespace pattern must be a non-empty string")
    components = tuple(
        part.casefold() for part in pattern.replace("\\", "/").split("/") if part
    )
    if not components or any(part in (".", "..") for part in components):
        raise WorkspaceContractError(f"unsafe namespace pattern {pattern!r}")
    return components


def _contains_window(haystack: tuple[str, ...], needle: tuple[str, ...]) -> bool:
    span = len(needle)
    for start in range(0, max(0, len(haystack) - span + 1)):
        if haystack[start : start + span] == needle:
            return True
    return False


@dataclass(frozen=True)
class RootGrant:
    """One location the caller may read, with the facets it covers.

    ``location`` may be spelled POSIX-style or Windows-style; it is normalized through
    the same :func:`~li.workspace.contract.parse_ref` a target is, so a grant and a
    candidate cannot disagree about whether they name the same folder.
    """

    root_id: str
    location: str = ""
    facets: tuple[str, ...] = FACETS
    #: namespaces denied *inside this root only* (root-relative, casefolded components)
    denied: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _ROOT_ID_RE.match(str(self.root_id)):
            raise WorkspaceContractError(
                f"root id {self.root_id!r} must match {_ROOT_ID_RE.pattern}"
            )
        if self.location.strip():
            # Validated with the same parser a target uses: a grant spelled Windows-style
            # and a candidate spelled POSIX-style must resolve to the same Ref.
            normalize_target(self.location)
        if not isinstance(self.facets, tuple) or any(
            facet not in FACET_SET for facet in self.facets
        ):
            raise WorkspaceContractError("facets must be a tuple of the eight facets")
        if not self.facets:
            raise WorkspaceContractError("a grant with no facets grants nothing")
        for pattern in self.denied:
            _namespace_parts(pattern)


@dataclass(frozen=True)
class AclDecision:
    ref: Ref
    access: str
    code: str = ""
    reason: str = ""
    #: the configured namespace that decided the refusal, or "" for a scope/default deny
    namespace: str = ""
    facet: str = ""

    def __post_init__(self) -> None:
        if self.access not in REPORTED_ACCESS:
            raise WorkspaceContractError(f"access must be one of {REPORTED_ACCESS}")
        if self.access != Access.PERMITTED.value and not self.code:
            raise WorkspaceContractError("a refusal must carry a structured code")

    @property
    def permitted(self) -> bool:
        return self.access == Access.PERMITTED.value

    def fault(self) -> CapabilityFault | None:
        if self.permitted:
            return None
        state = (
            AvailabilityState.DENIED
            if self.access == Access.DENIED.value
            else AvailabilityState.UNAVAILABLE
        )
        return CapabilityFault(
            state=state,
            capability=CAPABILITY,
            code=self.code,
            reason=self.reason,
            owner="HEZ",
            next_action="authority.grant",
            message="Part of that search was outside this task's permission.",
        )


@dataclass(frozen=True)
class AclPartition:
    """The only object a ranker may be handed.  Denied entries are not in it."""

    permitted: tuple[Candidate, ...] = ()
    denied: tuple[AclDecision, ...] = ()
    unreadable: int = 0
    skipped: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "permitted", tuple(self.permitted))
        object.__setattr__(self, "denied", tuple(self.denied))
        for name in ("unreadable", "skipped"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise WorkspaceContractError(f"{name} must be a non-negative int")

    @property
    def denied_count(self) -> int:
        return len(self.denied)

    def counts_by_namespace(self) -> tuple[tuple[str, int], ...]:
        """``(configured namespace, count)`` -- counts only, never the denied path."""
        tally: dict[str, int] = {}
        for decision in self.denied:
            key = decision.namespace or decision.code
            tally[key] = tally.get(key, 0) + 1
        return tuple(sorted(tally.items()))

    def keys(self) -> frozenset[str]:
        """Identity of what survived, for a ranking spy to assert against."""
        return frozenset(candidate.key for candidate in self.permitted)


@dataclass(frozen=True)
class AclScope:
    """The caller's access scope: granted roots, refused facets, denied namespaces.

    Constructed from a task's authority, never widened by retrieved content (§4.1).
    """

    authority_id: str
    grants: tuple[RootGrant, ...] = ()
    #: namespaces refused under *every* grant
    denied_namespaces: tuple[str, ...] = ()
    #: facets this caller may not ask at all, even for a granted root
    denied_facets: tuple[str, ...] = ()
    #: an explicit carry of ``secret``-classified records (default False -> deny)
    allow_secret: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.authority_id, str) or not self.authority_id.strip():
            raise WorkspaceContractError("authority_id is required")
        grants = tuple(self.grants)
        if any(not isinstance(grant, RootGrant) for grant in grants):
            raise WorkspaceContractError("grants must be a tuple of RootGrant")
        ids = [grant.root_id for grant in grants]
        if len(ids) != len(set(ids)):
            raise WorkspaceContractError("duplicate root_id in grants")
        for facet in self.denied_facets:
            if facet not in FACET_SET:
                raise WorkspaceContractError(f"unknown facet {facet!r}")
        for pattern in self.denied_namespaces:
            _namespace_parts(pattern)
        if type(self.allow_secret) is not bool:
            raise WorkspaceContractError("allow_secret must be bool")
        object.__setattr__(self, "grants", grants)
        object.__setattr__(self, "authority_id", self.authority_id.strip())

    # --- scope views ---------------------------------------------------------

    @property
    def roots(self) -> tuple[str, ...]:
        return tuple(sorted(grant.root_id for grant in self.grants))

    def root_locations(self) -> dict[str, str]:
        """``root_id -> location`` for the query builder and the backends."""
        return {
            grant.root_id: grant.location
            for grant in self.grants
            if grant.location.strip()
        }

    def grant_for(self, ref: Ref) -> RootGrant | None:
        for grant in self.grants:
            if grant.root_id == ref.root_id and ref.root_id:
                return grant
        return None

    def permits_facet(self, facet: str) -> bool:
        """Is the facet in scope for *some* grant at all?"""
        if facet in self.denied_facets:
            return False
        return any(facet in grant.facets for grant in self.grants)

    # --- the decision --------------------------------------------------------

    def decide(
        self,
        ref: Ref,
        *,
        facet: str = "filename",
        classification: str = "internal",
    ) -> AclDecision:
        """Decide one reference.  Default-deny: no matching grant means refused."""
        if facet not in FACET_SET:
            raise WorkspaceContractError(f"unknown facet {facet!r}")
        if facet in self.denied_facets:
            return AclDecision(
                ref=ref,
                access=Access.DENIED.value,
                code=CODE_FACET_DENIED,
                reason=f"the {facet} facet is outside this scope",
                facet=facet,
            )
        if not self.grants:
            return AclDecision(
                ref=ref,
                access=Access.DENIED.value,
                code=CODE_NO_GRANTS,
                reason="this authority carries no readable roots",
                facet=facet,
            )
        if not ref.root_id:
            return AclDecision(
                ref=ref,
                access=Access.DENIED.value,
                code=CODE_OUT_OF_SCOPE,
                reason=f"{ref.location} is outside every granted root",
                facet=facet,
            )
        grant = self.grant_for(ref)
        if grant is None or facet not in grant.facets:
            return AclDecision(
                ref=ref,
                access=Access.DENIED.value,
                code=CODE_OUT_OF_SCOPE,
                reason=f"{ref.wire} is not inside a root granted to this scope",
                facet=facet,
            )
        if classification == "secret" and not self.allow_secret:
            return AclDecision(
                ref=ref,
                access=Access.DENIED.value,
                code=CODE_CLASSIFICATION_DENIED,
                reason="the record is classified secret and this scope does not carry it",
                namespace="classification:secret",
                facet=facet,
            )
        components = ref.namespace_all
        for pattern in self.denied_namespaces:
            if _contains_window(components, _namespace_parts(pattern)):
                return AclDecision(
                    ref=ref,
                    access=Access.DENIED.value,
                    code=CODE_NAMESPACE_DENIED,
                    reason=f"namespace {pattern!r} is denied to this scope",
                    namespace=pattern,
                    facet=facet,
                )
        for pattern in grant.denied:
            if _contains_window(components, _namespace_parts(pattern)):
                return AclDecision(
                    ref=ref,
                    access=Access.DENIED.value,
                    code=CODE_NAMESPACE_DENIED,
                    reason=f"namespace {pattern!r} is denied inside {grant.root_id}",
                    namespace=f"{grant.root_id}/{pattern}",
                    facet=facet,
                )
        return AclDecision(ref=ref, access=Access.PERMITTED.value, facet=facet)

    def may_read(self, ref: Ref, *, facet: str = "filename") -> bool:
        """Backend pre-check: only a permitted location may be *opened* at all.

        A facet that must read bytes calls this first, so a denied namespace is never
        opened -- the refusal then cannot leak through an error message either.
        """
        return self.decide(ref, facet=facet).permitted

    def resolve(self, raw: object) -> Ref:
        """Normalize any spelling against this scope's declared roots."""
        return parse_ref(raw, roots=self.root_locations())

    def partition(self, candidates: Iterable[Candidate]) -> AclPartition:
        """The one route from candidates to ranking.  Denied entries stop here."""
        permitted: list[Candidate] = []
        denied: list[AclDecision] = []
        unreadable = 0
        skipped = 0
        for candidate in candidates:
            decision = self.decide(
                candidate.ref,
                facet=candidate.facet,
                classification=candidate.classification,
            )
            if decision.permitted:
                permitted.append(redact_candidate(candidate))
                continue
            if decision.access == Access.UNREADABLE.value:
                unreadable += 1
            elif decision.access == Access.SKIPPED.value:
                skipped += 1
            else:
                denied.append(decision)
        return AclPartition(
            permitted=tuple(permitted),
            denied=tuple(denied),
            unreadable=unreadable,
            skipped=skipped,
        )


# --- disclosure hygiene ------------------------------------------------------


def contains_any(haystack: str, needles: tuple[str, ...] | list[str]) -> bool:
    """Case-insensitive containment, used to prove a secret did not survive a filter."""
    folded = str(haystack).casefold()
    return any(needle.casefold() in folded for needle in needles if needle)


def redact(text: str, secrets: tuple[str, ...] | list[str]) -> str:
    """Replace every secret (any case) with :data:`REDACTION`.  Empty input is a no-op."""
    out = text
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        # Longest first, so a nested secret cannot survive inside a shorter replacement.
        folded = out.casefold()
        needle = secret.casefold()
        cursor = 0
        rebuilt: list[str] = []
        while True:
            hit = folded.find(needle, cursor)
            if hit < 0:
                break
            rebuilt.append(out[cursor:hit])
            rebuilt.append(REDACTION)
            cursor = hit + len(needle)
        rebuilt.append(out[cursor:])
        out = "".join(rebuilt)
    return out


def redact_candidate(candidate: Candidate) -> Candidate:
    """Strip credential literals out of the copy a caller will read (§4.1, §5.4).

    The reference and digest survive -- a permitted file stays findable -- but the
    excerpt and label never carry a secret value, even when the caller may read the file.
    """
    if not candidate.secret_values:
        return candidate
    return replace(
        candidate,
        excerpt=redact(candidate.excerpt, candidate.secret_values),
        label=redact(candidate.label, candidate.secret_values),
        terms=tuple(redact(term, candidate.secret_values) for term in candidate.terms),
    )
