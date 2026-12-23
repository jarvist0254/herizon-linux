"""Shared native-search wiring plus the owner-only policy surface (Phase 2).

One module answers the two questions Phase 2 keeps separating:

* *How does an entry point read the core?* ``CoreSearchProvider`` is the single
  retrieval surface for the search window, the assistant dispatch, the CLI and
  the desktop/file-manager launcher. It always asks the *current* owner policy
  before it searches, so a folder chosen in a file manager can never quietly
  become a second index; and when the core is unreachable it reports
  unavailability instead of substituting cached, chat-only or selected-folder
  answers.
* *Who may change that policy?* Not an ordinary caller. ``GuardedCoreClient``
  is the strongest surface the assistant, the CLI and any model-supplied text
  can obtain: it has no owner-policy mutation at all. A human owner change goes
  through ``OwnerSettings``, which requires an interactive OS authorization
  boundary (polkit/pkexec running one fixed helper) before any typed
  ``policy.set`` is issued.

Nothing here reads a privileged file, spawns a shell, or invents an account. The
helper's argv is two constant program paths; the policy document travels on
stdin as a fixed typed schema, and every word of the command line is a literal
of this file.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

from li import os_core_policy as policy
from li.os_assistance_protocol import Citation, SearchHit, SearchPage
from li.os_core_client import CoreClient, CoreError

#: The only socket an entry point uses, so every surface sees one identity.
DEFAULT_SOCKET = policy.DEFAULT_SOCKET_PATH
PROVIDER_TIMEOUT_SECONDS = 10.0
DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 1000

#: Typed actions that carry no owner-authority change. An ordinary caller may
#: hold these; they are read, verification and rescan requests only.
READ_EFFECT_ACTIONS = frozenset(
    {
        "ping",
        "status",
        "progress",
        "search",
        "read",
        "policy.status",
        "index.verify",
        "index.rescan",
    }
)

#: Typed actions that mutate the durable owner authority. Reachable only through
#: an authorized owner boundary, never from an ordinary client or model text.
OWNER_POLICY_ACTIONS = frozenset({"policy.set", "index.pause", "index.resume"})

POLKIT_SETTINGS_ACTION = "org.jehorizon.herizon.core.settings"
SETTINGS_HELPER_PATH = "/usr/lib/herizon/herizon-core-settings-helper"
PKEXEC_PATH = "/usr/bin/pkexec"
DEFAULT_POLICY_DOCUMENT_PATH = "/etc/herizon-core/policy.default.json"
SEARCH_DESKTOP_ENTRY = "/usr/share/applications/herizon-search.desktop"
SEARCH_LAUNCHER_PATH = "/usr/local/bin/herizon-search"

AUTHORIZATION_TIMEOUT_SECONDS = 120.0
MAX_POLICY_DOCUMENT_BYTES = 32 * 1024

#: The fixed schema of one owner change. Unknown keys are refused, so no
#: command, path or shell word can ride along inside a policy request.
OWNER_CHANGE_SCHEMA = "herizon-core-owner-change-v1"

# Mirrors of the service's own bounds for policy.set, so a request is refused
# here rather than round-tripping a value the core would reject anyway.
MAX_POLICY_LIST_ITEMS = 64
MAX_POLICY_PATH_CHARS = 4096

STATE_AVAILABLE = "available"
STATE_PARTIAL = "partial"
STATE_UNAVAILABLE = "unavailable"

#: Transport failures keep their identity here; a stale answer is never one.
UNAVAILABLE_CODES = frozenset(
    {"service_unreachable", "request_timeout", "connection_failed", "empty_response",
     "invalid_response", "response_mismatch", "response_too_large"}
)

UNAVAILABLE_DETAIL = (
    "The native search core is unreachable, so no file results are shown. Nothing is being "
    "substituted: results from an older index, a chat answer or a folder-local search are not "
    "a stand-in for current local files."
)


class SettingsError(Exception):
    """A refusal from this layer. ``code`` is stable and machine readable."""

    def __init__(self, code: str, message: str, *, context=None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.context = context

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "context": self.context}


class CoreUnavailable(SettingsError):
    """The service could not be reached or answered unusably."""

    def __init__(self, message: str, *, detail=None):
        super().__init__("core_unavailable", message, context={"cause": detail or UNAVAILABLE_DETAIL})
        self.cause_detail = detail or UNAVAILABLE_DETAIL


def _clean_path(value, field_name: str) -> str:
    if not isinstance(value, str):
        raise SettingsError("invalid_scope_field", f"{field_name} must be a string")
    try:
        return policy.normalize_path(value, field_name=field_name)
    except policy.PolicyError as refused:
        raise SettingsError(refused.code, refused.message) from refused


def _path_list(values, field_name: str):
    if values is None:
        return None
    if isinstance(values, str) or not isinstance(values, (list, tuple)):
        raise SettingsError("invalid_scope_field", f"{field_name} must be a list of absolute paths")
    if len(values) > MAX_POLICY_LIST_ITEMS:
        raise SettingsError(
            "scope_field_too_large", f"{field_name} exceeds {MAX_POLICY_LIST_ITEMS} entries"
        )
    cleaned = []
    for item in values:
        path = _clean_path(item, field_name)
        if len(path) > MAX_POLICY_PATH_CHARS:
            raise SettingsError("scope_field_too_large", f"{field_name} entry exceeds the length bound")
        blocked = policy.blocked_namespace_prefix(path)
        if blocked is not None:
            raise SettingsError(
                "root_in_live_os_namespace",
                f"{path} is inside {blocked}, a live OS interface rather than document storage",
            )
        if path not in cleaned:
            cleaned.append(path)
    return tuple(cleaned)


# --- the client surface an ordinary caller may hold --------------------------


class GuardedCoreClient:
    """Read/effect-only view of the core: owner policy mutation is impossible.

    The refusal sits at the one chokepoint every typed method funnels through
    (:meth:`call`), so a typed action added later cannot slip past as a
    read-only-looking method. The owner-only methods are still *present* and
    raise a typed refusal instead of an ``AttributeError``, because a caller
    that asks for them has to be told why, not left guessing.
    """

    def __init__(self, client=None, *, socket_path=None, timeout=PROVIDER_TIMEOUT_SECONDS):
        if client is not None and socket_path is not None:
            raise SettingsError("invalid_client", "pass either a client or a socket path, not both")
        self._socket_path = socket_path if socket_path is not None else DEFAULT_SOCKET
        self._timeout = float(timeout)
        self._built = client

    # -- transport --
    @property
    def client(self) -> CoreClient:
        if self._built is None:
            self._built = CoreClient(self._socket_path, timeout=self._timeout)
        return self._built

    @property
    def socket_path(self) -> str:
        return self._socket_path

    @property
    def permitted_actions(self) -> frozenset:
        return READ_EFFECT_ACTIONS

    @property
    def refused_actions(self) -> frozenset:
        return OWNER_POLICY_ACTIONS

    def call(self, action, **arguments):
        if action in OWNER_POLICY_ACTIONS:
            raise self._refusal(action)
        return self.client.call(action, **arguments)

    def data(self, action, **arguments):
        return self.call(action, **arguments)["data"]

    def _refusal(self, action):
        return SettingsError(
            "owner_authorization_required",
            f"{action} changes owner authority and is not available to this caller; change it from "
            "Herizon settings, where an authorized owner confirms it through the system policy agent",
            context={"action": action, "polkit_action": POLKIT_SETTINGS_ACTION},
        )

    # -- typed read/effect surface --
    def ping(self):
        return self.client.ping()

    def status(self, *, detail="brief"):
        return self.client.status(detail=detail)

    def progress(self):
        return self.client.progress()

    def search(self, query, **arguments):
        return self.client.search(query, **arguments)

    def read(self, path, **arguments):
        return self.client.read(path, **arguments)

    def policy_status(self):
        return self.client.policy_status()

    def index_verify(self, *, limit=5000):
        return self.client.index_verify(limit=limit)

    def index_rescan(self, *, reason="client-request"):
        return self.client.index_rescan(reason=reason)

    # -- owner-only surface: reachable only as a typed refusal --
    def policy_set(self, **arguments):
        raise self._refusal("policy.set")

    def index_pause(self):
        raise self._refusal("index.pause")

    def index_resume(self):
        raise self._refusal("index.resume")


# --- current owner scope ----------------------------------------------------


@dataclass(frozen=True)
class OwnerScope:
    """The durable owner authority as the core reports it *right now*."""

    mode: str
    roots: tuple = ()
    exclusions: tuple = ()
    indexing_paused: bool = False
    generation: int = 1
    reduced_authority: bool = False
    scope_root_count: int = 0
    admin_groups: tuple = ()

    @property
    def restricted(self) -> bool:
        return self.mode == policy.POLICY_MODE_RESTRICTED

    @property
    def full(self) -> bool:
        return self.mode == policy.POLICY_MODE_FULL

    def contains(self, path: str) -> bool:
        return any(policy.path_within(_clean_path(path, "path"), root) for root in self.roots)

    def is_excluded(self, path: str) -> bool:
        return any(policy.path_within(_clean_path(path, "path"), excluded) for excluded in self.exclusions)

    def to_dict(self) -> dict:
        return {
            "mode": self.mode,
            "roots": list(self.roots),
            "exclusions": list(self.exclusions),
            "indexing_paused": self.indexing_paused,
            "generation": self.generation,
            "reduced_authority": self.reduced_authority,
            "scope_root_count": self.scope_root_count,
            "admin_groups": list(self.admin_groups),
        }

    @classmethod
    def from_status(cls, document) -> "OwnerScope":
        """Build from a ``policy.status`` reply (or its ``policy`` sub-document)."""
        if not isinstance(document, dict):
            raise CoreUnavailable("owner policy status was not a document")
        payload = document.get("policy") if isinstance(document.get("policy"), dict) else document
        mode = payload.get("mode")
        if mode not in (policy.POLICY_MODE_FULL, policy.POLICY_MODE_RESTRICTED):
            raise CoreUnavailable("owner policy reported an unknown scope mode", detail=f"mode={mode!r}")
        generation = payload.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool) or generation < 1:
            raise CoreUnavailable(
                "owner policy reported no usable generation", detail=f"generation={generation!r}"
            )
        scope = cls(
            mode=mode,
            roots=_path_list(payload.get("roots") or [], "roots") or (),
            exclusions=_path_list(payload.get("exclusions") or [], "exclusions") or (),
            indexing_paused=bool(payload.get("indexing_paused", False)),
            generation=generation,
            reduced_authority=bool(payload.get("reduced_authority", False)),
            scope_root_count=int(payload.get("scope_root_count") or 0),
            admin_groups=tuple(payload.get("admin_groups") or policy.ADMIN_GROUP_NAMES),
        )
        if scope.mode == policy.POLICY_MODE_RESTRICTED and not scope.roots:
            # A restricted scope that names no root is a contradiction: refusing
            # to search beats inventing a scope for someone else's files.
            raise CoreUnavailable(
                "owner policy says restricted but names no root, so nothing is searched until an owner corrects it",
                detail="restricted mode requires at least one explicit root",
            )
        return scope


# --- retrieval result ------------------------------------------------------


@dataclass(frozen=True)
class CoreSearchResult:
    """One answer from the shared core, labelled with the authority it used."""

    state: str
    query: str
    hits: tuple = ()
    page: SearchPage = None
    scope: OwnerScope = None
    notices: tuple = ()
    coverage: dict = field(default_factory=dict)
    error: str | None = None

    @property
    def served(self) -> bool:
        return self.state in (STATE_AVAILABLE, STATE_PARTIAL)

    def to_dict(self) -> dict:
        return {
            "state": self.state,
            "query": self.query,
            "results": [dict(hit) for hit in self.hits],
            "scope": self.scope.to_dict() if self.scope else None,
            "notices": list(self.notices),
            "coverage": dict(self.coverage),
            "error": self.error,
        }


def canonical_identity(hit) -> dict:
    """The one file identity every entry point shows for a current result."""
    source = hit if isinstance(hit, dict) else getattr(hit, "__dict__", {})
    def value(key, default=None):
        found = source.get(key, default)
        return default if found is None else found
    path = value("path", "")
    return {
        "path": path,
        "name": value("name", os.path.basename(path.rstrip("/")) or path or "/"),
        "kind": value("kind", "file"),
        "size": int(value("size", 0)),
        "mtime_ns": int(value("mtime_ns", 0)),
        "dev": value("dev"),
        "ino": value("ino"),
        "mount_id": value("mount_id"),
        "digest": value("content_hash") or value("digest"),
        "protected_content": bool(value("protected_content", False)),
        "identity_state": value("identity_state", "unverified"),
        "trusted": bool(value("trusted", False)),
        "policy_generation": int(value("policy_generation", 0)),
    }


def identity_summary(identity: dict) -> str:
    """A factual one-line summary: the core search reply carries no excerpt text."""
    pieces = [
        identity["kind"],
        f"{identity['size']} bytes",
        f"identity {identity['identity_state']}",
    ]
    if identity["digest"]:
        pieces.append(f"sha256 {str(identity['digest'])[:16]}…")
    if identity["protected_content"]:
        pieces.append("contents protected (name and metadata only)")
    return " · ".join(pieces)


def _incompleteness(reply: dict) -> tuple[bool, str | None]:
    """Say whether the core's own reply admits that it is not the whole answer.

    Every signal here is a field the service reported about *this* reply; none of
    it is inferred from the hit count. An answer with no hits and one of these
    flags is "nothing was confirmed yet", not "nothing matches" -- which is the
    difference between telling the owner the index is behind and telling them
    their file does not exist.
    """
    reasons: list = []
    if reply.get("partial"):
        reasons.append("the core's indexing pass was not complete when it answered")
    if reply.get("verify_capped"):
        reasons.append("identity re-checks were capped for this page, so some rows are unverified")
    if reply.get("page_truncated"):
        reasons.append("the core truncated this page")
    dropped = reply.get("dropped") or {}
    for name in sorted(dropped):
        count = int(dropped.get(name) or 0)
        if count:
            reasons.append(f"{count} row(s) were dropped by the core ({name})")
    if reply.get("next_offset") is not None:
        reasons.append("further matches exist beyond this page")
    return bool(reasons), ("; ".join(reasons) if reasons else None)


def _page_state(reply: dict) -> str:
    return STATE_PARTIAL if _incompleteness(reply)[0] else STATE_AVAILABLE


# --- the shared retrieval surface ------------------------------------------


class CoreSearchProvider:
    """Every Phase 2 entry point reads the core through this one object.

    The scope question is answered by the *service*, from the durable owner
    policy, on every request. A caller-supplied folder is therefore either a
    narrowing inside a current restricted authority or a no-op with a notice; it
    is never an index of its own, and an outage is never papered over.
    """

    source = "herizon-core"

    def __init__(self, client=None, *, socket_path=None, timeout=PROVIDER_TIMEOUT_SECONDS,
                 page_limit=DEFAULT_PAGE_LIMIT):
        self.client = (
            client if isinstance(client, GuardedCoreClient) else GuardedCoreClient(
                client, socket_path=socket_path, timeout=timeout
            )
        )
        self.page_limit = max(1, min(int(page_limit), MAX_PAGE_LIMIT))

    # -- availability and authority --
    def availability(self) -> dict:
        """Never raises: an outage is reported as a state, not as a fallback."""
        try:
            self.client.ping()
            scope = self.current_scope()
        except (CoreError, SettingsError) as failure:
            return {
                "state": STATE_UNAVAILABLE,
                "detail": getattr(failure, "message", str(failure)),
                "cause": getattr(failure, "cause_detail", None) or UNAVAILABLE_DETAIL,
                "scope": None,
            }
        state = STATE_AVAILABLE
        detail = []
        if scope.indexing_paused:
            detail.append("indexing is paused by the owner, so results reflect the last recorded pass")
        try:
            progress = self.client.progress()
        except (CoreError, SettingsError) as failure:
            state = STATE_PARTIAL
            detail.append(f"indexing progress is unknown ({getattr(failure, 'code', 'progress_unavailable')})")
        else:
            if progress.get("partial") or not progress.get("complete"):
                state = STATE_PARTIAL
                detail.append("the indexing pass is not complete yet")
            if int(progress.get("error_dirs") or 0) or int(progress.get("voided_dirs") or 0):
                detail.append("some directories could not be fully recorded")
            stale = int(progress.get("stale_entries") or 0)
            if stale:
                detail.append(f"{stale} recorded entry/ies no longer match the current file")
        return {
            "state": state,
            "detail": "; ".join(detail) or "the native search core answered from current owner policy",
            "scope": scope.to_dict(),
        }

    def current_scope(self) -> OwnerScope:
        try:
            return OwnerScope.from_status(self.client.policy_status())
        except CoreError as unreachable:
            raise CoreUnavailable(
                "cannot read the current owner policy from the native search core",
                detail=f"{unreachable.code}: {unreachable.message}",
            ) from unreachable

    # -- retrieval --
    def search(
        self,
        query,
        *,
        root_paths: Sequence[str] = (),
        root_ids: Sequence[str] = (),
        mode="auto",
        limit=None,
        offset=0,
        kinds=None,
        verify="identity",
    ) -> CoreSearchResult:
        if not isinstance(query, str) or not query.strip():
            raise SettingsError("invalid_query", "a search needs a non-empty query")
        if "\x00" in query:
            raise SettingsError("invalid_query", "a search query cannot contain a NUL")
        scope = self.current_scope()
        notices: list = []
        requested = _requested_roots(scope, root_paths=root_paths, root_ids=root_ids, notices=notices)
        size = self.page_limit if limit is None else max(1, min(int(limit), MAX_PAGE_LIMIT))
        try:
            reply = self.client.search(
                query,
                mode=mode,
                limit=size,
                offset=int(offset),
                kinds=list(kinds) if kinds else None,
                verify=verify,
            )
        except CoreError as failure:
            if failure.code in UNAVAILABLE_CODES:
                raise CoreUnavailable(
                    "the native search core did not answer this query",
                    detail=f"{failure.code}: {failure.message}",
                ) from failure
            raise SettingsError(failure.code, failure.message, context=failure.context) from failure
        if not isinstance(reply, dict) or not isinstance(reply.get("hits"), list):
            raise CoreUnavailable("the native search core answered with an unusable search page")
        hits = []
        dropped_generation = 0
        dropped_excluded = 0
        narrowed_out = 0
        for row in reply["hits"]:
            identity = canonical_identity(row)
            generation = int(identity["policy_generation"] or 0)
            if generation and generation != scope.generation:
                # A row stamped under a revoked grant is not served to a caller.
                dropped_generation += 1
                continue
            if scope.is_excluded(identity["path"]):
                dropped_excluded += 1
                continue
            if requested is not None and not any(
                policy.path_within(identity["path"], root) for root in requested
            ):
                narrowed_out += 1
                continue
            hits.append(identity)
        if dropped_generation:
            notices.append(
                f"{dropped_generation} row(s) were stamped under an earlier owner policy generation and were not served"
            )
        if dropped_excluded:
            notices.append(f"{dropped_excluded} row(s) fell inside a current owner exclusion")
        if requested is not None:
            notices.append(
                "results were narrowed to the owner's current restricted root(s); the core index is unchanged"
            )
            if narrowed_out:
                notices.append(f"{narrowed_out} row(s) were outside the folder selected for this query")
        incomplete, reason = _incompleteness(reply)
        if incomplete:
            # Consumers that render notices, rather than the page object, get the
            # core's own admission too; a short answer must never read as "done".
            notices.append(f"this answer is incomplete: {reason}")
        page = self._page(reply, hits, scope)
        coverage = dict(reply.get("coverage") or {})
        coverage.update(
            {
                "policy_generation": scope.generation,
                "policy_mode": scope.mode,
                "requested_roots": list(requested or ()),
                "served_results": len(hits),
            }
        )
        return CoreSearchResult(
            state=_page_state(reply),
            query=query,
            hits=tuple(hits),
            page=page,
            scope=scope,
            notices=tuple(notices),
            coverage=coverage,
        )

    def _page(self, reply: dict, hits: Sequence[dict], scope: OwnerScope) -> SearchPage:
        """Carry core results in the page shape every caller already reads.

        ``assistance_search._citation`` is deliberately not used here: it validates
        a root-*relative* path parsed off an untrusted wire, while a core result is
        an absolute canonical path reported by the service itself. The field names
        stay identical so the serialized shape is unchanged; the authoritative
        identity (device, inode, mount, generation) travels in ``CoreSearchResult.hits``.

        ``complete`` and ``stale_reason`` carry what the core itself admitted about
        this reply, never the hit count: an empty *incomplete* answer is not an
        empty *complete* one.
        """
        results = []
        for identity in hits:
            citation = Citation(
                root_id=str(identity["mount_id"] or f"policy-{scope.mode}"),
                relative_path=identity["path"],
                generation=scope.generation,
                size=identity["size"],
                mtime_ns=identity["mtime_ns"],
                digest=identity["digest"] or "",
                source_kind="metadata" if identity["protected_content"] or not identity["digest"] else "text",
            )
            results.append(SearchHit(citation, identity["name"] or identity["path"], identity_summary(identity)))
        next_offset = reply.get("next_offset")
        incomplete, stale = _incompleteness(reply)
        return SearchPage(tuple(results), str(next_offset) if next_offset is not None else None,
                          not incomplete, stale)

    # -- current-file proof --
    def read_current(self, target, *, offset=0, max_bytes=None, expect=None) -> dict:
        """Bytes of the *current* file, checked against the result's identity.

        The device, inode, size and mtime (plus the recorded hash when there is
        one) travel with the request, so a rename-and-replace between search and
        read is a refusal from the core rather than a different file.
        """
        identity = canonical_identity(target)
        if not identity["path"]:
            raise SettingsError("invalid_target", "a current read needs a result path")
        expected = dict(expect or {})
        for key, value in (
            ("expect_dev", identity["dev"]),
            ("expect_ino", identity["ino"]),
            ("expect_size", identity["size"]),
            ("expect_mtime_ns", identity["mtime_ns"]),
        ):
            if value is not None:
                expected.setdefault(key, value)
        if identity["digest"] and "expect_hash" not in expected and not identity["protected_content"]:
            expected["expect_hash"] = identity["digest"]
        arguments = dict(expected)
        if max_bytes is not None:
            arguments["max_bytes"] = int(max_bytes)
        try:
            return self.client.read(identity["path"], offset=int(offset), **arguments)
        except CoreError as failure:
            if failure.code in UNAVAILABLE_CODES:
                raise CoreUnavailable(
                    "the native search core did not answer the current-file read",
                    detail=f"{failure.code}: {failure.message}",
                ) from failure
            if failure.code == "stale_identity":
                raise SettingsError(
                    "current_file_changed",
                    "the file changed between the search result and this read, so no bytes were served",
                    context={"reason": failure.message},
                ) from failure
            raise SettingsError(failure.code, failure.message, context=failure.context) from failure


def _requested_roots(scope: OwnerScope, *, root_paths, root_ids, notices: list):
    """Turn a caller's folder selection into a narrowing, or refuse it.

    Returns ``None`` when no narrowing applies -- the full local namespace is the
    default, and a folder choice cannot replace the index -- and the tuple of
    requested paths when the owner policy explicitly restricts authority.
    """
    requested_paths = [path for path in (root_paths or ()) if isinstance(path, str) and path]
    if root_ids and not requested_paths:
        # Legacy saved folder choices are only evidence of an old interface; they
        # never select an index of their own.
        notices.append(
            "saved folder choices do not select a search index; the native core searches the owner's current scope"
        )
        return None
    if not requested_paths:
        return None
    if scope.full:
        notices.append(
            "the current owner scope is the full local namespace, so the selected folder does not narrow this search"
        )
        return None
    resolved = []
    outside = []
    for path in requested_paths:
        clean = _clean_path(path, "selected folder")
        if any(policy.path_within(clean, root) for root in scope.roots):
            if clean not in resolved:
                resolved.append(clean)
        else:
            outside.append(clean)
    if outside:
        raise SettingsError(
            "outside_owner_scope",
            "the owner policy restricts search to its listed roots, so "
            + ", ".join(outside)
            + " was not searched",
            context={"roots": list(scope.roots), "outside": outside, "generation": scope.generation},
        )
    return tuple(resolved)


# --- owner policy change ----------------------------------------------------


@dataclass(frozen=True)
class PolicyChange:
    """The fixed typed schema of one owner policy change.

    Unknown keys are impossible by construction, so nothing but these typed
    fields can reach the core: no command, no shell word, no free-form text
    lifted from a conversation.
    """

    mode: str | None = None
    roots: tuple | None = None
    exclusions: tuple | None = None
    indexing_paused: bool | None = None
    expected_generation: int | None = None
    release_restrictions: bool = False

    def changed_fields(self) -> tuple:
        names = []
        if self.mode is not None:
            names.append("mode")
        if self.roots is not None:
            names.append("roots")
        if self.exclusions is not None:
            names.append("exclusions")
        if self.indexing_paused is not None:
            names.append("indexing_paused")
        return tuple(names)

    def normalized(self) -> "PolicyChange":
        """Type-check the fixed schema before anything else is considered.

        A field of the wrong type is refused here rather than at apply time, so a
        document that is not exactly this schema never reaches an owner boundary,
        a subprocess or the core.
        """
        if self.mode is not None and self.mode not in (
            policy.POLICY_MODE_FULL,
            policy.POLICY_MODE_RESTRICTED,
        ):
            raise SettingsError("invalid_policy_mode", f"unknown mode {self.mode!r}")
        if self.indexing_paused is not None and not isinstance(self.indexing_paused, bool):
            raise SettingsError("invalid_scope_field", "indexing_paused must be boolean")
        generation = self.expected_generation
        if generation is not None and (not isinstance(generation, int) or isinstance(generation, bool)
                                       or generation < 1):
            raise SettingsError("invalid_expected_generation", "expected_generation must be a positive integer")
        return PolicyChange(
            mode=self.mode,
            roots=_path_list(self.roots, "roots") if self.roots is not None else None,
            exclusions=_path_list(self.exclusions, "exclusions") if self.exclusions is not None else None,
            indexing_paused=self.indexing_paused,
            expected_generation=generation,
            release_restrictions=bool(self.release_restrictions),
        )

    def validate(self, current: OwnerScope) -> dict:
        """Return the ``policy.set`` arguments, refusing anything unsafe."""
        change = self.normalized()
        if not change.changed_fields():
            raise SettingsError("no_change_requested", "an owner policy change must name at least one field")
        if not isinstance(change.expected_generation, int) or isinstance(change.expected_generation, bool):
            raise SettingsError(
                "stale_policy_change", "an owner change must carry the generation it was prepared against"
            )
        if change.expected_generation != current.generation:
            raise SettingsError(
                "policy_generation_conflict",
                "the owner policy changed while this was prepared; review the current scope and decide again",
                context={
                    "current_generation": current.generation,
                    "prepared_against": change.expected_generation,
                },
            )
        if change.mode is not None and change.mode not in (
            policy.POLICY_MODE_FULL,
            policy.POLICY_MODE_RESTRICTED,
        ):
            raise SettingsError("invalid_policy_mode", f"unknown mode {change.mode!r}")
        if change.indexing_paused is not None and not isinstance(change.indexing_paused, bool):
            raise SettingsError("invalid_scope_field", "indexing_paused must be boolean")
        widening = change.mode == policy.POLICY_MODE_FULL and current.restricted
        if widening and not change.release_restrictions:
            raise SettingsError(
                "owner_confirmation_required",
                "this widens a restricted owner scope back to the full local namespace, so an owner must "
                "confirm the release explicitly",
                context={
                    "preserved_roots": list(current.roots),
                    "preserved_exclusions": list(current.exclusions),
                    "preserved_pause": current.indexing_paused,
                },
            )
        if change.roots is not None and not change.roots:
            raise SettingsError("empty_restricted_roots", "a root list cannot be emptied; choose full scope instead")
        if change.exclusions is not None and change.exclusions == () and current.exclusions:
            raise SettingsError(
                "owner_confirmation_required",
                "this drops every owner exclusion, so an owner must confirm it by naming the new list",
            )
        effective_mode = change.mode or current.mode
        if effective_mode == policy.POLICY_MODE_RESTRICTED:
            effective_roots = change.roots if change.roots is not None else current.roots
            if not effective_roots:
                raise SettingsError("empty_restricted_roots", "restricted mode needs at least one explicit root")
        if not _has_effective_difference(change, current):
            raise SettingsError(
                "no_change_requested",
                "every named field already holds that value, so this would add a policy generation for nothing",
            )
        arguments = {"expected_generation": change.expected_generation}
        if change.mode is not None:
            arguments["mode"] = change.mode
        if change.roots is not None:
            arguments["roots"] = list(change.roots)
        if change.exclusions is not None:
            arguments["exclusions"] = list(change.exclusions)
        if change.indexing_paused is not None:
            arguments["indexing_paused"] = bool(change.indexing_paused)
        return arguments

    def to_document(self, *, action_id: str = POLKIT_SETTINGS_ACTION) -> dict:
        return {
            "schema": OWNER_CHANGE_SCHEMA,
            "action_id": action_id,
            "mode": self.mode,
            "roots": list(self.roots) if self.roots is not None else None,
            "exclusions": list(self.exclusions) if self.exclusions is not None else None,
            "indexing_paused": self.indexing_paused,
            "expected_generation": self.expected_generation,
            "release_restrictions": bool(self.release_restrictions),
        }

    def canonical_text(self, *, action_id: str = POLKIT_SETTINGS_ACTION) -> str:
        return json.dumps(self.to_document(action_id=action_id), sort_keys=True) + "\n"


_DOCUMENT_FIELDS = {
    "schema",
    "action_id",
    "mode",
    "roots",
    "exclusions",
    "indexing_paused",
    "expected_generation",
    "release_restrictions",
}


def _has_effective_difference(change: "PolicyChange", current: OwnerScope) -> bool:
    """Would any named field actually move? A no-op change still bumps generation."""
    if change.mode is not None and change.mode != current.mode:
        return True
    if change.indexing_paused is not None and change.indexing_paused != current.indexing_paused:
        return True
    for provided, carried in ((change.roots, current.roots), (change.exclusions, current.exclusions)):
        if provided is not None and sorted(provided) != sorted(carried):
            return True
    return False


def parse_owner_change_document(raw) -> tuple:
    """Fixed-schema parsing shared by this client and the root-only helper.

    Any unknown key, wrong type, oversized list, non-absolute path, control
    character or missing generation is refused here, before anything reaches the
    core. The helper re-runs this same function after re-reading the document, so
    a caller cannot pre-validate its way past the helper.
    """
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > MAX_POLICY_DOCUMENT_BYTES:
            raise SettingsError("document_too_large", "the policy change document exceeds the bound")
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError as refused:
            raise SettingsError("invalid_policy_document", "the document is not UTF-8") from refused
    if isinstance(raw, PolicyChange):
        change = raw.normalized()
        if change.expected_generation is None:
            raise SettingsError("stale_policy_change", "an owner change must carry its generation")
        return change, change.canonical_text()
    if not isinstance(raw, str):
        raise SettingsError("invalid_policy_document", "the policy change document must be text")
    if len(raw.encode("utf-8")) > MAX_POLICY_DOCUMENT_BYTES:
        raise SettingsError("document_too_large", "the policy change document exceeds the bound")
    try:
        document = json.loads(raw)
    except ValueError as refused:
        raise SettingsError("invalid_policy_document", f"not JSON: {refused}") from refused
    if not isinstance(document, dict):
        raise SettingsError("invalid_policy_document", "the document must be an object")
    unknown = sorted(set(document) - _DOCUMENT_FIELDS)
    if unknown:
        raise SettingsError("unknown_policy_field", f"unknown fields {unknown}")
    missing = sorted(_DOCUMENT_FIELDS - set(document))
    if missing:
        raise SettingsError("missing_policy_field", f"missing fields {missing}")
    if document["schema"] != OWNER_CHANGE_SCHEMA:
        raise SettingsError("unsupported_schema", f"expected {OWNER_CHANGE_SCHEMA}")
    if document["action_id"] != POLKIT_SETTINGS_ACTION:
        raise SettingsError(
            "unknown_authorization_action", f"{document['action_id']!r} is not the owner settings action"
        )
    if not isinstance(document["release_restrictions"], bool):
        raise SettingsError("invalid_scope_field", "release_restrictions must be boolean")
    change = PolicyChange(
        mode=document["mode"],
        roots=document["roots"],
        exclusions=document["exclusions"],
        indexing_paused=document["indexing_paused"],
        expected_generation=document["expected_generation"],
        release_restrictions=document["release_restrictions"],
    ).normalized()
    return change, change.canonical_text()


# --- authorization boundary ------------------------------------------------


@dataclass(frozen=True)
class AuthorizationResult:
    granted: bool
    code: str
    message: str
    generation_after: int | None = None
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "granted": self.granted,
            "code": self.code,
            "message": self.message,
            "generation_after": self.generation_after,
        }


def _subprocess_runner(argv, payload: str) -> tuple:
    """The only subprocess this layer performs: two constant words, no shell."""
    completed = subprocess.run(
        list(argv),
        input=payload.encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=AUTHORIZATION_TIMEOUT_SECONDS,
        check=False,
        shell=False,
    )
    return completed.returncode, completed.stdout, completed.stderr


class PkexecOwnerBoundary:
    """Human owner changes cross an interactive OS authorization boundary.

    ``pkexec`` is asked for one annotated action whose exec path is the fixed
    settings helper; the policy document travels on stdin, never as a command
    word, and the helper refuses to act unless it is running as root. No shell
    string is built, nothing in the argv comes from the document, and a cancelled
    prompt is reported as a refusal rather than quietly retried.
    """

    name = "pkexec"

    def __init__(self, *, action_id: str = POLKIT_SETTINGS_ACTION, helper_path: str = SETTINGS_HELPER_PATH,
                 pkexec_path: str = PKEXEC_PATH, runner: Callable[[Sequence[str], str], tuple] | None = None):
        if action_id != POLKIT_SETTINGS_ACTION:
            raise SettingsError("unknown_authorization_action", f"{action_id!r} is not a declared action")
        for value, name in ((helper_path, "helper_path"), (pkexec_path, "pkexec_path")):
            if not isinstance(value, str) or not value.startswith("/") or any(
                mark in value for mark in ("\x00", "\n", " ", "\t")
            ):
                raise SettingsError(
                    "invalid_helper_path", f"{name} must be a constant absolute path with no spaces"
                )
        self.action_id = action_id
        self.helper_path = helper_path
        self.pkexec_path = pkexec_path
        self._runner = runner or _subprocess_runner
        self.calls = []

    @property
    def argv(self) -> tuple:
        """Two literal program paths: nothing a caller can influence."""
        return (self.pkexec_path, self.helper_path)

    def authorize(self, document_text: str) -> AuthorizationResult:
        argv = self.argv
        self.calls.append(list(argv))
        try:
            returncode, stdout, stderr = self._runner(argv, document_text)
        except subprocess.TimeoutExpired:
            raise SettingsError(
                "authorization_timeout", "The owner change could not be confirmed in time. "
                "Review the current scope before trying again."
            ) from None
        except FileNotFoundError:
            raise SettingsError(
                "authorization_unavailable", "no system policy agent is available to authorize an owner change"
            ) from None
        except OSError as failure:
            raise SettingsError(
                "authorization_unavailable", f"the settings helper could not run: {failure.strerror or failure}"
            ) from failure
        verdict = parse_verdict(returncode, stdout, stderr)
        if not verdict.granted:
            raise SettingsError(verdict.code, verdict.message, context={"exit_code": returncode})
        return verdict


def parse_verdict(returncode: int, stdout, stderr) -> AuthorizationResult:
    text = (stdout or b"").decode("utf-8", errors="replace").strip()
    line = text.splitlines()[-1] if text else ""
    try:
        document = json.loads(line) if line else {}
    except ValueError:
        document = {}
    if not isinstance(document, dict):
        document = {}
    if returncode == 0 and document.get("granted") is True:
        generation = document.get("generation_after")
        usable = isinstance(generation, int) and not isinstance(generation, bool)
        return AuthorizationResult(
            True,
            "granted",
            str(document.get("message") or "the owner policy was changed"),
            generation_after=generation if usable else None,
            raw=document,
        )
    if returncode in (126, 127):
        return AuthorizationResult(
            False,
            "authorization_denied",
            "the authorization was not granted, so the owner policy was not changed",
        )
    if document.get("code"):
        return AuthorizationResult(
            False,
            str(document["code"]),
            str(document.get("message") or "the settings helper refused the change"),
        )
    detail = (stderr or b"").decode("utf-8", errors="replace").strip()[:400]
    return AuthorizationResult(
        False,
        "authorization_failed",
        f"the settings helper refused the change{': ' + detail if detail else ''}",
    )


# --- owner settings --------------------------------------------------------


@dataclass(frozen=True)
class SettingsReceipt:
    """What an owner change actually did, read back from the core afterwards."""

    state: str
    message: str
    before: OwnerScope
    after: OwnerScope
    changed: tuple
    generation_after: int | None = None

    def to_dict(self) -> dict:
        return {
            "state": self.state,
            "message": self.message,
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
            "changed": list(self.changed),
            "generation_after": self.generation_after,
        }


@dataclass(frozen=True)
class MigrationPlan:
    """What a migration must persist, and what it must never grant by itself."""

    required: bool
    reason: str
    preserved: dict
    proposed_roots: list
    legacy_root_paths: list
    generation: int

    def to_dict(self) -> dict:
        return {
            "required": self.required,
            "reason": self.reason,
            "preserved": dict(self.preserved),
            "proposed_roots": list(self.proposed_roots),
            "legacy_root_paths": list(self.legacy_root_paths),
            "owner_policy_generation": self.generation,
        }

    def restricted_change(self) -> PolicyChange:
        """The owner-confirmed change that keeps the previously explicit roots."""
        return PolicyChange(
            mode=policy.POLICY_MODE_RESTRICTED,
            roots=tuple(self.proposed_roots),
            exclusions=tuple(self.preserved.get("exclusions") or ()),
            indexing_paused=self.preserved.get("indexing_paused"),
            expected_generation=self.generation,
        )


class OwnerSettings:
    """The owner-side control surface: read the scope, change it only with proof.

    Every mutation is composed against the generation that was read a moment
    earlier, then authorized by the boundary, then read back from the core before
    it is reported as done. A refusal, a cancelled prompt or an unreadable core
    leaves the durable policy untouched.
    """

    def __init__(self, *, provider=None, boundary=None, runner=None,
                 action_id: str = POLKIT_SETTINGS_ACTION):
        if action_id != POLKIT_SETTINGS_ACTION:
            raise SettingsError("unknown_authorization_action", f"{action_id!r} is not a declared action")
        self.provider = provider or CoreSearchProvider()
        self.boundary = boundary if boundary is not None else PkexecOwnerBoundary(
            action_id=action_id, runner=runner
        )
        self.action_id = action_id

    # -- read side --
    def current_scope(self) -> OwnerScope:
        return self.provider.current_scope()

    def availability(self) -> dict:
        return self.provider.availability()

    def shipped_default(self, path: str = DEFAULT_POLICY_DOCUMENT_PATH):
        """The packaged reference default on this machine, if it is the default.

        Read-only and non-essential. Anything that is not the shipped owner default
        (full mode, nothing named, not paused, no egress claim) is reported as
        absent rather than used, so a tampered or hand-edited copy can never look
        like an authority source.
        """
        try:
            with open(path, "r", encoding="utf-8") as handle:
                document = json.loads(handle.read(MAX_POLICY_DOCUMENT_BYTES))
        except (OSError, ValueError):
            return None
        if not isinstance(document, dict):
            return None
        if (document.get("mode") != policy.POLICY_MODE_FULL or document.get("roots")
                or document.get("exclusions") or document.get("indexing_paused")
                or document.get("cloud_disclosure") is not False):
            return None
        return document

    # -- composition --
    def change(self, *, mode=None, roots=None, exclusions=None, indexing_paused=None,
               release_restrictions=False) -> PolicyChange:
        scope = self.current_scope()
        return PolicyChange(
            mode=mode,
            roots=_path_list(roots, "roots") if roots is not None else None,
            exclusions=_path_list(exclusions, "exclusions") if exclusions is not None else None,
            indexing_paused=indexing_paused,
            expected_generation=scope.generation,
            release_restrictions=bool(release_restrictions),
        )

    def set_indexing_paused(self, paused: bool) -> SettingsReceipt:
        if not isinstance(paused, bool):
            raise SettingsError("invalid_scope_field", "the indexing pause state must be boolean")
        return self.apply(self.change(indexing_paused=paused))

    def set_exclusions(self, exclusions) -> SettingsReceipt:
        return self.apply(self.change(exclusions=list(exclusions or ())))

    def set_scope(self, mode: str, roots=None, *, release_restrictions=False) -> SettingsReceipt:
        if mode not in (policy.POLICY_MODE_FULL, policy.POLICY_MODE_RESTRICTED):
            raise SettingsError("invalid_policy_mode", f"unknown mode {mode!r}")
        return self.apply(self.change(mode=mode, roots=roots, release_restrictions=release_restrictions))

    def migration_plan(self, *, legacy_root_paths: Iterable[str] = ()) -> MigrationPlan:
        """What migration must persist, without granting anything new.

        ``legacy_root_paths`` are folders the old selected-scope interface had
        registered. They are evidence of an explicit restriction someone chose, so
        a not-yet-migrated machine *proposes* them as restricted roots rather than
        silently defaulting to full scope; nothing is applied without an owner.
        """
        scope = self.current_scope()
        legacy = tuple(dict.fromkeys(_path_list(list(legacy_root_paths), "roots") or ()))
        preserved = {
            "mode": scope.mode,
            "roots": list(scope.roots),
            "exclusions": list(scope.exclusions),
            "indexing_paused": scope.indexing_paused,
        }
        if scope.restricted or scope.exclusions or scope.indexing_paused:
            return MigrationPlan(
                required=False,
                reason=(
                    "the current owner policy already carries explicit restrictions, so migration changes "
                    "nothing: the roots, exclusions and pause state stay exactly as recorded"
                ),
                preserved=preserved,
                proposed_roots=list(scope.roots),
                legacy_root_paths=list(legacy),
                generation=scope.generation,
            )
        if legacy:
            return MigrationPlan(
                required=True,
                reason=(
                    "the durable owner policy is full scope while folders had been chosen explicitly; an owner "
                    "must confirm keeping them as restricted roots or accept the full local namespace"
                ),
                preserved=preserved,
                proposed_roots=list(legacy),
                legacy_root_paths=list(legacy),
                generation=scope.generation,
            )
        return MigrationPlan(
            required=False,
            reason="full local scope is the default and no explicit restriction was found to preserve",
            preserved=preserved,
            proposed_roots=[],
            legacy_root_paths=[],
            generation=scope.generation,
        )

    def apply(self, change: PolicyChange) -> SettingsReceipt:
        scope = self.current_scope()
        arguments = change.validate(scope)
        document_text = change.canonical_text(action_id=self.action_id)
        boundary = getattr(self, "boundary", None)
        if boundary is None or not callable(getattr(boundary, "authorize", None)):
            raise SettingsError(
                "authorization_unavailable",
                "no owner authorization boundary is configured, so the owner policy cannot be changed"
            )
        verdict = boundary.authorize(document_text)
        after = self._scope_after_change(scope)
        if after.generation <= scope.generation:
            return SettingsReceipt(
                state="uncertain",
                message=(
                    "authorization was granted but the core did not report a newer policy generation; "
                    "review the scope before relying on it"
                ),
                before=scope,
                after=after,
                changed=change.changed_fields(),
                generation_after=getattr(verdict, "generation_after", None),
            )
        mismatch = _change_mismatch(after, arguments)
        if mismatch:
            return SettingsReceipt(
                state="uncertain",
                message="the core's scope no longer matches the authorized change: " + mismatch,
                before=scope,
                after=after,
                changed=change.changed_fields(),
                generation_after=getattr(verdict, "generation_after", None),
            )
        return SettingsReceipt(
            state="observed",
            message=getattr(verdict, "message", "the owner policy was changed"),
            before=scope,
            after=after,
            changed=change.changed_fields(),
            generation_after=after.generation,
        )

    def _scope_after_change(self, before: OwnerScope) -> OwnerScope:
        try:
            return self.current_scope()
        except CoreUnavailable:
            return before


def _change_mismatch(scope: OwnerScope, arguments: dict) -> str | None:
    for key in ("mode", "indexing_paused"):
        expected = arguments.get(key)
        if expected is None:
            continue
        if getattr(scope, key) != expected:
            return f"{key} is {getattr(scope, key)!r}, not {expected!r}"
    for key in ("roots", "exclusions"):
        expected = arguments.get(key)
        if expected is None:
            continue
        actual = list(scope.roots if key == "roots" else scope.exclusions)
        if sorted(actual) != sorted(expected):
            return f"{key} is {actual!r}, not {sorted(expected)!r}"
    if scope.mode == policy.POLICY_MODE_RESTRICTED and not scope.roots:
        return "restricted mode carries no root"
    return None


# --- shared construction helpers ------------------------------------------


def core_client(socket_path=None, *, timeout=PROVIDER_TIMEOUT_SECONDS) -> GuardedCoreClient:
    """The client every ordinary entry point holds: no owner mutation at all."""
    return GuardedCoreClient(socket_path=socket_path or DEFAULT_SOCKET, timeout=timeout)


def default_provider(socket_path=None, *, timeout=PROVIDER_TIMEOUT_SECONDS, **arguments) -> CoreSearchProvider:
    return CoreSearchProvider(core_client(socket_path, timeout=timeout), **arguments)


def default_owner_settings(socket_path=None, **arguments) -> OwnerSettings:
    return OwnerSettings(provider=default_provider(socket_path, **arguments))


__all__ = [
    "AUTHORIZATION_TIMEOUT_SECONDS",
    "AuthorizationResult",
    "CoreSearchProvider",
    "CoreSearchResult",
    "CoreUnavailable",
    "DEFAULT_PAGE_LIMIT",
    "DEFAULT_POLICY_DOCUMENT_PATH",
    "DEFAULT_SOCKET",
    "GuardedCoreClient",
    "MAX_POLICY_DOCUMENT_BYTES",
    "MAX_POLICY_LIST_ITEMS",
    "MigrationPlan",
    "OWNER_CHANGE_SCHEMA",
    "OWNER_POLICY_ACTIONS",
    "OwnerScope",
    "OwnerSettings",
    "PKEXEC_PATH",
    "POLKIT_SETTINGS_ACTION",
    "PkexecOwnerBoundary",
    "PolicyChange",
    "READ_EFFECT_ACTIONS",
    "SEARCH_DESKTOP_ENTRY",
    "SEARCH_LAUNCHER_PATH",
    "SETTINGS_HELPER_PATH",
    "STATE_AVAILABLE",
    "STATE_PARTIAL",
    "STATE_UNAVAILABLE",
    "SettingsError",
    "SettingsReceipt",
    "UNAVAILABLE_CODES",
    "UNAVAILABLE_DETAIL",
    "canonical_identity",
    "core_client",
    "default_owner_settings",
    "default_provider",
    "parse_owner_change_document",
    "parse_verdict",
]
