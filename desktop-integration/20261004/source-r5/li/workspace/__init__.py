"""Semantic workspace service -- ACL-first search across the eight facets (HZ-062).

ARCHITECTURE.md §7 in one sentence: one platform-neutral query contract over filename,
metadata, content, OCR, embeddings, apps, settings and registered actions, where
*"retrieval enforces the caller's access scope before ranking, shows source/freshness/
index state and falls back to deterministic exact search."*

The order is enforced in :meth:`SemanticWorkspace.search`, which is why this module exists
instead of letting each facet rank its own results:

1. every wired facet is asked for **candidates** (nothing has been ranked or shown);
2. :meth:`li.workspace.acl.AclScope.partition` filters them -- **before any score is
   computed**;
3. only permitted candidates reach ``self._scorer`` (one call each, which is what lets a
   test *prove* a denied candidate never got ranked);
4. exact matching (:mod:`li.workspace.fallback`, index-free) is merged in first;
5. freshness and index state are attached to whatever survives, and a stale or untrusted
   hit is demoted to candidate-only (``usable_for_action == False``);
6. the result reports per-facet state on the §5.5 ladder plus the
   unreadable/skipped/stale/denied counts, and :class:`WorkspaceResult` *refuses to
   construct itself* as ``COMPLETE`` while any of those is non-zero (§5.4: "Do not turn
   any of these into 'done.'").

Adapter injection follows ``li/voice`` (HZ-004 map §C: "Adapters are **injected** ... so a
missing device fails closed rather than silently degrading"): a facet with no backend
reports ``NOT_CHECKED`` with a code; an OCR facet with no engine reports ``UNAVAILABLE``
with a code; neither is ever an empty list dressed up as "nothing found".

Reuse, not duplication (§12, per the HZ-004 source map):

* ``li/rag/index.py::tokenize`` is the tokenizer for every candidate term here;
* ``li/local_retrieval.py::LocalRetriever`` is adapted as a content candidate generator by
  :func:`rag_index_facet`;
* ``li/capabilities/windows_inventory.py`` supplies the app-record shape and
  ``filter_secret_keys`` for the settings facet;
* ``li/file_operations.py`` selected-root + coverage semantics are what
  :class:`WorkspaceResult`'s unreadable/skipped/truncated accounting models.  That module
  is deliberately **not** imported: its module scope reaches ``ctypes.windll`` (Known
  Folder Desktop), and §13 #12 forbids a native-API assumption in the shared query
  contract.  Every platform-specific import in this file is inside a function for the same
  reason, so ``import li.workspace`` cannot pull one.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState
from li.workspace.acl import AclPartition, AclScope, RootGrant, secret_named
from li.workspace.contract import (
    FACETS,
    LIVE_GENERATION,
    Candidate,
    FacetOutcome,
    FacetReport,
    Ref,
    Scorer,
    WorkspaceContractError,
    WorkspaceHit,
    WorkspaceQuery,
    WorkspaceResult,
    facet_rank,
    make_provenance,
    record_digest,
)
from li.workspace.fallback import normalize_text, scan as exact_scan
from li.workspace.freshness import (
    DEFAULT_MAX_AGE_SECONDS,
    Clock,
    Freshness,
    IndexState,
    Reader,
    Reverification,
    digest_of_bytes,
    fixed_clock,
    index_state as index_state_of,
    reverify,
    utc_now,
)
from li.workspace.ocr import OcrFacet, ocr_capable

__all__ = [
    "AclScope",
    "AvailabilityState",
    "Candidate",
    "Facet",
    "FacetOutcome",
    "FacetReport",
    "IndexState",
    "Listed",
    "OcrFacet",
    "Ref",
    "Reverification",
    "RootGrant",
    "SemanticWorkspace",
    "WorkspaceContractError",
    "WorkspaceHit",
    "WorkspaceQuery",
    "WorkspaceResult",
    "actions_facet",
    "apps_facet",
    "availability_ladder",
    "default_scorer",
    "embeddings_facet",
    "fixed_clock",
    "index_state_of",
    "ocr_facet",
    "rag_index_facet",
    "reverify",
    "settings_facet",
    "walk_listing",
]


class _FacetNamespace:
    """Attribute access to the canonical facet names: ``Facet.EMBEDDINGS == "embeddings"``.

    A caller cannot typo a facet into a query, and a facet list stays one expression
    instead of eight string literals that each platform renames differently.
    """

    def __init__(self, names: tuple[str, ...]) -> None:
        for name in names:
            object.__setattr__(self, name.upper(), name)
        object.__setattr__(self, "_names", names)

    def __iter__(self) -> Iterable[str]:
        return iter(self._names)

    def __contains__(self, item: object) -> bool:
        return item in self._names

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return f"Facet{self._names!r}"


#: The eight facets of the §7 contract.
Facet = _FacetNamespace(FACETS)

#: A facet backend: ``provider(query, scope) -> FacetOutcome``.
FacetProvider = Callable[[WorkspaceQuery, AclScope], FacetOutcome]
#: A live listing: ``listing(scope) -> iterable of Listed``.
Listing = Callable[[AclScope], Iterable["Listed"]]

CODE_FACET_NOT_WIRED = "HZ_WORKSPACE_FACET_NOT_WIRED"
CODE_FACET_BACKEND_FAILED = "HZ_WORKSPACE_FACET_BACKEND_FAILED"
CODE_LISTING_PARTIAL = "HZ_WORKSPACE_LISTING_PARTIAL"
CODE_OUTSIDE_NAMED_ROOTS = "HZ_WORKSPACE_OUTSIDE_NAMED_ROOTS"

#: An exact match outranks any scored match; the number is a rank marker, not a measure.
EXACT_SCORE = 1_000.0

#: Directory names a real walk never descends into -- the same generated-scratch
#: reasoning ``li/rag/index.py::SKIP_DIRS`` records (indexing them makes retrieval worse
#: in proportion to how busy the machine has been).
DEFAULT_SKIP_NAMES: frozenset[str] = frozenset(
    {".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache", ".mypy_cache"}
)


@dataclass(frozen=True)
class Listed:
    """One live observation of one location, as a listing hands it to the facets.

    Three states, per §5.4, and they are not interchangeable:

    * ``payload`` set -- readable, its content may become a content/OCR candidate;
    * ``payload is None and not unreadable`` -- the backend chose not to read it (a
      binary, an oversize file): counted **skipped**;
    * ``unreadable=True`` -- a read was attempted and failed: counted **unreadable**.

    A skipped entry is still *listed*, so ``filename`` and ``metadata`` may still match
    it; only the content/OCR facets lose it.
    """

    location: object
    observed_at: str | None = None
    payload: bytes | str | None = None
    metadata: Mapping[str, str] = field(default_factory=dict)
    classification: str = "internal"
    secret_values: tuple[str, ...] = ()
    unreadable: bool = False
    obj_type: str = "file"
    index_generation: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.location, (str, Path)) and not hasattr(
            self.location, "__fspath__"
        ):
            raise WorkspaceContractError("listed location must be str, Path or os.PathLike")
        if type(self.unreadable) is not bool:
            raise WorkspaceContractError("unreadable must be bool")
        if self.classification not in ("public", "internal", "secret"):
            raise WorkspaceContractError("classification must be public|internal|secret")
        if not hasattr(self.metadata, "items"):
            raise WorkspaceContractError("metadata must be a mapping")


# --- small shared helpers ----------------------------------------------------


def _text_of(payload: bytes | str) -> str:
    return payload if isinstance(payload, str) else bytes(payload).decode("utf-8", "replace")


def _as_bytes(payload: bytes | str) -> bytes:
    return payload.encode("utf-8", "replace") if isinstance(payload, str) else bytes(payload)


def digest_of_text(value: str) -> str:
    """``sha256`` over the exact text a candidate was built from."""
    return digest_of_bytes(value.encode("utf-8"))


def digest_of_record(*parts: object) -> str:
    """``sha256`` over a non-byte record (a name, a metadata line, an app, an action)."""
    return record_digest(*parts)


def _excerpt(text: str, limit: int = 240) -> str:
    collapsed = " ".join(text.split())
    return collapsed if len(collapsed) <= limit else collapsed[:limit].rstrip() + "…"


def _tokens(text: str) -> tuple[str, ...]:
    """Reuse the lane's identifier-aware tokenizer rather than fork a weaker one."""
    from li.rag.index import tokenize

    return tuple(tokenize(text))


def _is_stamp(value: object) -> bool:
    from li.hz.values import BusinessValueError, parse_iso8601_utc

    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parse_iso8601_utc(value)
    except BusinessValueError:
        return False
    return True


def _stamp(value: object, now: str) -> str:
    """A usable timestamp in the canonical ``Z`` form, else this search's observation time."""
    from li.hz.values import parse_iso8601_utc

    if not _is_stamp(value):
        return now
    return parse_iso8601_utc(str(value)).isoformat().replace("+00:00", "Z")


def _age_seconds(observed_at: str, now: str) -> int | None:
    from li.hz.values import parse_iso8601_utc

    if not _is_stamp(observed_at):
        return None
    seconds = int((parse_iso8601_utc(now) - parse_iso8601_utc(observed_at)).total_seconds())
    return seconds if seconds >= 0 else None


def availability_ladder() -> tuple[str, ...]:
    """The §5.5 ladder, re-exported so a facet report cannot invent a state."""
    return tuple(state.value for state in AvailabilityState)


# --- the built-in listing-backed facets -------------------------------------


def _resolve(scope: AclScope, location: object) -> Ref:
    return scope.resolve(location)


def filename_candidates(
    listed: Sequence[Listed],
    scope: AclScope,
    *,
    observed_at: str,
    index_generation: str | None = None,
) -> tuple[Candidate, ...]:
    """The ``filename``/path facet: one candidate per *listed* location."""
    out: list[Candidate] = []
    for entry in listed:
        ref = _resolve(scope, entry.location)
        label = ref.name
        out.append(
            Candidate(
                ref=ref,
                facet=Facet.FILENAME,
                obj_type=entry.obj_type,
                label=label,
                terms=tuple(_tokens(label)),
                excerpt=ref.relative,
                digest=digest_of_record("filename", label),
                observed_at=_stamp(entry.observed_at, observed_at),
                index_generation=entry.index_generation or LIVE_GENERATION,
                classification=entry.classification,
                provenance_source="observed",
                secret_values=entry.secret_values,
            )
        )
    return tuple(out)


def metadata_candidates(
    listed: Sequence[Listed],
    scope: AclScope,
    *,
    observed_at: str,
    index_generation: str | None = None,
) -> tuple[Candidate, ...]:
    """The ``metadata`` facet: size/type/modified-style fields, never the body."""
    out: list[Candidate] = []
    for entry in listed:
        if not entry.metadata:
            continue
        ref = _resolve(scope, entry.location)
        flat = " ".join(f"{key}={entry.metadata[key]}" for key in sorted(entry.metadata))
        out.append(
            Candidate(
                ref=ref,
                facet=Facet.METADATA,
                obj_type=entry.obj_type,
                label=ref.name,
                terms=tuple(_tokens(flat)),
                excerpt=_excerpt(flat),
                digest=digest_of_record("metadata", flat),
                observed_at=_stamp(entry.observed_at, observed_at),
                index_generation=entry.index_generation or LIVE_GENERATION,
                classification=entry.classification,
                provenance_source="observed",
                secret_values=entry.secret_values,
            )
        )
    return tuple(out)


def content_candidates(
    listed: Sequence[Listed],
    scope: AclScope,
    *,
    observed_at: str,
    index_generation: str | None = None,
) -> tuple[Candidate, ...]:
    """The ``content`` facet over a live read (the index-free form of the facet)."""
    out: list[Candidate] = []
    for entry in listed:
        if entry.unreadable or entry.payload is None:
            continue
        ref = _resolve(scope, entry.location)
        text = _text_of(entry.payload)
        out.append(
            Candidate(
                ref=ref,
                facet=Facet.CONTENT,
                obj_type=entry.obj_type,
                label=ref.name,
                terms=tuple(_tokens(text)),
                excerpt=_excerpt(text),
                digest=digest_of_text(text),
                observed_at=_stamp(entry.observed_at, observed_at),
                index_generation=index_generation or entry.index_generation or LIVE_GENERATION,
                classification=entry.classification,
                provenance_source="observed",
                secret_values=entry.secret_values,
            )
        )
    return tuple(out)


def walk_listing(
    roots: Mapping[str, str] | None = None,
    *,
    read_payload: bool = True,
    max_bytes: int = 1_000_000,
    skip_names: frozenset[str] = DEFAULT_SKIP_NAMES,
    classify: Callable[[Path], str] | None = None,
) -> Listing:
    """A real filesystem listing built on stdlib ``pathlib`` only.

    Two properties worth stating, because they are the whole reason to use this instead of
    ``rglob``:

    * a directory the scope denies is never **descended into and never opened** -- the
      refusal happens during the walk, so a denied namespace cannot leak through an error
      message either;
    * the order is ``sorted`` at every level, so a listing (and therefore a result) does
      not depend on directory order, which differs between filesystems.
    """

    def _listing(scope: AclScope) -> Iterable[Listed]:
        locations = dict(scope.root_locations())
        if not locations and roots:
            locations = dict(roots)
        for root_id in sorted(locations):
            base = Path(locations[root_id])
            if not base.is_dir():
                continue
            for path in _walk(base, scope, skip_names):
                try:
                    stat = path.stat()
                except OSError:
                    yield Listed(location=str(path), unreadable=True)
                    continue
                observed = (
                    datetime.fromtimestamp(stat.st_mtime, timezone.utc)
                    .isoformat()
                    .replace("+00:00", "Z")
                )
                entry_metadata = {
                    "size": str(stat.st_size),
                    "modified": observed,
                    "root": root_id,
                }
                base_classification = classify(path) if classify is not None else "internal"
                if base_classification not in ("public", "internal", "secret"):
                    base_classification = "internal"
                # A name the inherited baseline already treats as credential-bearing
                # (``li/local_retrieval.py::_eligible`` refuses such a path outright) is
                # at least ``secret`` here, so the ACL gate -- not a matcher -- decides.
                credential_named = secret_named(path.name)
                classification = "secret" if credential_named else base_classification
                if (
                    not read_payload
                    or stat.st_size > max_bytes
                    or credential_named
                ):
                    # A credential-named file is *classified*, never opened to decide:
                    # reading it is the behaviour this lane exists to remove.  Such an
                    # entry is not ``unreadable`` (nobody tried) -- it is a skip carrying
                    # its classification, so the ACL gate decides, not a matcher.
                    yield Listed(
                        location=str(path),
                        observed_at=observed,
                        metadata=entry_metadata,
                        classification=classification,
                    )
                    continue
                try:
                    payload = path.read_bytes()
                except OSError:
                    yield Listed(
                        location=str(path),
                        observed_at=observed,
                        metadata=entry_metadata,
                        unreadable=True,
                        classification=classification,
                    )
                    continue
                yield Listed(
                    location=str(path),
                    observed_at=observed,
                    payload=payload,
                    metadata=entry_metadata,
                    classification=classification,
                )

    return _listing


def _walk(base: Path, scope: AclScope, skip_names: frozenset[str]):
    """Depth-first, sorted, and refusing to *enter* a denied namespace."""
    stack = [base]
    while stack:
        current = stack.pop()
        try:
            children = sorted(current.iterdir())
        except OSError:
            continue
        for child in children:
            if child.name in skip_names:
                continue
            if not scope.may_read(scope.resolve(str(child)), facet=Facet.FILENAME):
                continue
            if child.is_dir():
                stack.append(child)
            elif child.is_file():
                yield child


def listing_facet(
    facet: str,
    listing: Listing,
    *,
    clock: Clock = utc_now,
    index_generation: str | None = None,
) -> FacetProvider:
    """Expose one of the three listing facets (``filename``/``metadata``/``content``)."""
    if facet not in (Facet.FILENAME, Facet.METADATA, Facet.CONTENT):
        raise WorkspaceContractError(f"{facet!r} is not a listing facet")
    makers = {
        Facet.FILENAME: filename_candidates,
        Facet.METADATA: metadata_candidates,
        Facet.CONTENT: content_candidates,
    }

    def _provide(query: WorkspaceQuery, scope: AclScope) -> FacetOutcome:
        now = clock()
        listed = tuple(listing(scope))
        unread_refs = tuple(
            sorted(
                {
                    scope.resolve(entry.location).wire
                    for entry in listed
                    if entry.unreadable
                }
            )
        )
        skipped_refs = (
            tuple(
                sorted(
                    {
                        scope.resolve(entry.location).wire
                        for entry in listed
                        if entry.payload is None and not entry.unreadable
                    }
                )
            )
            if facet == Facet.CONTENT
            else ()
        )
        candidates = makers[facet](
            listed, scope, observed_at=now, index_generation=index_generation
            if facet == Facet.CONTENT
            else None,
        )
        partial = bool(unread_refs) or bool(skipped_refs)
        state = AvailabilityState.DEGRADED if partial else AvailabilityState.AVAILABLE
        return FacetOutcome(
            facet=facet,
            state=state,
            candidates=candidates,
            unread_refs=unread_refs,
            skipped_refs=skipped_refs,
            code=CODE_LISTING_PARTIAL if partial else "",
            reason=(
                f"{len(unread_refs)} unreadable and {len(skipped_refs)} skipped entr(ies)"
                if partial
                else ""
            ),
            next_action="retrieval.rerun" if partial else "operator.review",
        )

    return _provide


def ocr_facet(ocr: OcrFacet, listing: Listing) -> FacetProvider:
    """The OCR facet: payloads come from the (already scope-pruned) listing."""

    def _provide(query: WorkspaceQuery, scope: AclScope) -> FacetOutcome:
        probe = ocr.probe()
        if probe.state is not AvailabilityState.AVAILABLE:
            return probe
        records: list[tuple[Ref, bytes]] = []
        secrets: list[str] = []
        for entry in listing(scope):
            if entry.payload is None or entry.unreadable:
                continue
            ref = scope.resolve(entry.location)
            if not ocr_capable(ref) or not scope.may_read(ref, facet=Facet.OCR):
                continue
            records.append((ref, _as_bytes(entry.payload)))
            secrets.extend(entry.secret_values)
        return ocr.read(records, observed_at=utc_now(), secret_values=tuple(secrets))

    return _provide


# --- record-shaped facets ----------------------------------------------------


def _slug(text: str) -> str:
    from li.hz.values import stable_id

    return stable_id("ws", text).split("-", 1)[1]


def apps_facet(enumerator: Callable[[], Sequence[object]] | None = None) -> FacetProvider:
    """Adapt an installed-app inventory to the ``apps`` facet.

    The HZ-004 map names ``li/capabilities/windows_inventory.py`` as this facet's source;
    ``enumerator`` returns records shaped like its ``InstalledAppRecord`` (duck-typed on
    purpose: importing that module runs its package ``__init__``, which reaches
    ``ctypes`` through ``li/file_operations`` -- fine in a Windows adapter, not something
    the shared contract may do).  Secret-bearing fields are rejected by that record type
    already; the facet re-checks the fields it publishes.
    """

    def _provide(query: WorkspaceQuery, scope: AclScope) -> FacetOutcome:
        if enumerator is None:
            return FacetOutcome(
                facet=Facet.APPS,
                state=AvailabilityState.NOT_CHECKED,
                code="HZ_WORKSPACE_APPS_INVENTORY_NOT_CHECKED",
                reason="no installed-app inventory is wired on this host",
                next_action="adapter.provide_inventory",
            )
        try:
            records = tuple(enumerator())
        except Exception as exc:  # noqa: BLE001 - a failed inventory is a structured state
            return FacetOutcome(
                facet=Facet.APPS,
                state=AvailabilityState.UNAVAILABLE,
                code="HZ_WORKSPACE_APPS_INVENTORY_FAILED",
                reason=f"the installed-app inventory raised {type(exc).__name__}",
                next_action="adapter.retry_inventory",
            )
        candidates: list[Candidate] = []
        unread_refs: list[str] = []
        for position, record in enumerate(records):
            name = str(getattr(record, "name", "") or "").strip()
            if not name:
                # A record with no name cannot be addressed, so it is named by position:
                # it must show up as an unreadable entry, not as a silently smaller list.
                unread_refs.append(f"apps://record-{position}")
                continue
            fields = {}
            for key in ("publisher", "version", "install_location", "shortcut_path", "source", "presence"):
                value = getattr(record, key, None)
                if value in (None, ""):
                    continue
                fields[key] = str(getattr(value, "value", value))
            blob = " ".join(
                [name] + [f"{key}={fields[key]}" for key in sorted(fields)]
            )
            candidates.append(
                Candidate(
                    ref=scope.resolve(f"apps://{_slug(name)}"),
                    facet=Facet.APPS,
                    obj_type="app",
                    label=name,
                    terms=tuple(_tokens(blob)),
                    excerpt=_excerpt(", ".join(f"{k}={v}" for k, v in sorted(fields.items()))),
                    digest=digest_of_record("app", blob),
                    observed_at=None,
                    index_generation=LIVE_GENERATION,
                    provenance_source="observed",
                    secret_values=_secrets_in(blob),
                )
            )
        unread_refs = tuple(sorted(set(unread_refs)))
        return FacetOutcome(
            facet=Facet.APPS,
            state=AvailabilityState.AVAILABLE if not unread_refs else AvailabilityState.DEGRADED,
            candidates=tuple(candidates),
            unread_refs=unread_refs,
            code="HZ_WORKSPACE_APPS_RECORD_INCOMPLETE" if unread_refs else "",
            reason=(
                f"{len(unread_refs)} inventory record(s) had no name" if unread_refs else ""
            ),
        )

    return _provide


def settings_facet(reader: Callable[[], Mapping[str, object]] | None = None) -> FacetProvider:
    """OS settings/preferences, with secret-named keys stripped and *counted*.

    ``li/capabilities/windows_inventory.py::filter_secret_keys`` is the reuse point (it
    already encodes "never retain a password/token/credential field"); imported inside the
    provider, and if it is unavailable the facet falls back to an equivalent name test --
    but never to reading the key.
    """

    def _provide(query: WorkspaceQuery, scope: AclScope) -> FacetOutcome:
        if reader is None:
            return FacetOutcome(
                facet=Facet.SETTINGS,
                state=AvailabilityState.NOT_CHECKED,
                code="HZ_WORKSPACE_SETTINGS_NOT_CHECKED",
                reason="no settings provider is wired on this host",
                next_action="adapter.provide_settings",
            )
        try:
            raw = dict(reader())
        except Exception as exc:  # noqa: BLE001 - structured refusal, never a silent zero
            return FacetOutcome(
                facet=Facet.SETTINGS,
                state=AvailabilityState.UNAVAILABLE,
                code="HZ_WORKSPACE_SETTINGS_READ_FAILED",
                reason=f"the settings reader raised {type(exc).__name__}",
                next_action="adapter.retry_settings",
            )
        try:
            from li.capabilities.windows_inventory import filter_secret_keys

            clean = filter_secret_keys(raw)
        except Exception:  # noqa: BLE001 - no such module on this OS: apply the same rule
            clean = {key: value for key, value in raw.items() if not _secret_named(str(key))}
        candidates: list[Candidate] = []
        for key in sorted(clean, key=str):
            value = clean[key]
            text = f"{key}={value}"
            candidates.append(
                Candidate(
                    ref=scope.resolve(f"settings://{_slug(str(key))}"),
                    facet=Facet.SETTINGS,
                    obj_type="setting",
                    label=str(key),
                    terms=tuple(_tokens(text)),
                    excerpt=_excerpt(str(value)),
                    digest=digest_of_record("setting", text),
                    observed_at=None,
                    index_generation=LIVE_GENERATION,
                    provenance_source="observed",
                    secret_values=_secrets_in(text),
                )
            )
        stripped = tuple(sorted({str(key) for key in raw} - {str(key) for key in clean}))
        if stripped:
            # The key existed and was *not read*: that is a named skip, not an absence.
            # The reference stays inside the outcome -- the caller sees the count.
            return FacetOutcome(
                facet=Facet.SETTINGS,
                state=AvailabilityState.DEGRADED,
                candidates=tuple(candidates),
                skipped_refs=stripped,
                code="HZ_WORKSPACE_SETTINGS_KEYS_NOT_READ",
                reason=f"{len(stripped)} secret-named setting(s) were not read",
                next_action="authority.grant",
            )
        return FacetOutcome(
            facet=Facet.SETTINGS, state=AvailabilityState.AVAILABLE, candidates=tuple(candidates)
        )

    return _provide


def actions_facet(
    catalog: Callable[[], Sequence[Mapping[str, object]]]
    | Mapping[str, Mapping[str, object]]
    | None = None,
) -> FacetProvider:
    """Registered actions as a facet of the *same* contract (§7 names them).

    Searchable, never executable from here: a hit carries the registered reference, and an
    action adapter still has to :func:`~li.workspace.freshness.reverify` its current
    target before an effect (§7, and ``li/hz/plan.py`` keeps the effect typed).
    """

    def _provide(query: WorkspaceQuery, scope: AclScope) -> FacetOutcome:
        if catalog is None:
            return FacetOutcome(
                facet=Facet.ACTIONS,
                state=AvailabilityState.NOT_CHECKED,
                code="HZ_WORKSPACE_ACTIONS_CATALOG_NOT_CHECKED",
                reason="no registered-action catalog is wired",
                next_action="registry.attach",
            )
        items = catalog() if callable(catalog) else catalog
        entries = (
            [(key, dict(items[key])) for key in sorted(items)]
            if isinstance(items, Mapping)
            else [(index, dict(item)) for index, item in enumerate(items)]
        )
        candidates: list[Candidate] = []
        for key, record in entries:
            action_id = str(record.get("action_id") or key)
            title = str(record.get("title") or action_id)
            blob = " ".join(f"{k}={record[k]}" for k in sorted(record))
            candidates.append(
                Candidate(
                    ref=scope.resolve(f"actions://{_slug(action_id)}"),
                    facet=Facet.ACTIONS,
                    obj_type="action",
                    label=title,
                    terms=tuple(_tokens(blob)),
                    excerpt=_excerpt(blob),
                    digest=digest_of_record("action", blob),
                    observed_at=None,
                    index_generation=LIVE_GENERATION,
                    provenance_source="derived",
                )
            )
        return FacetOutcome(
            facet=Facet.ACTIONS, state=AvailabilityState.AVAILABLE, candidates=tuple(candidates)
        )

    return _provide


def embeddings_facet(
    search: Callable[[str, int], Sequence[Mapping[str, object]]] | None = None,
    *,
    generation: str = "",
) -> FacetProvider:
    """The embeddings facet behind an injected vector search.

    Unwired, it reports ``NOT_CHECKED``: this box has no qualified embedding model, and
    ``li/rag/index.py`` records the reason verbatim ("no embedding model pulled on this
    box, and pulling one would add a model to a 16 GiB budget the tournament is
    measuring").  Reporting that as ``UNAVAILABLE`` would claim a refusal the lane has not
    made, and reporting an empty candidate list would claim nobody said anything -- both
    are lies, and §13 #3 forbids rendering either as success.
    """

    def _provide(query: WorkspaceQuery, scope: AclScope) -> FacetOutcome:
        if search is None:
            return FacetOutcome(
                facet=Facet.EMBEDDINGS,
                state=AvailabilityState.NOT_CHECKED,
                code="HZ_WORKSPACE_EMBEDDINGS_NOT_CHECKED",
                reason="no embedding index is qualified on this host",
                next_action="adapter.provide_vector_index",
            )
        try:
            rows = search(query.text, max(1, query.limit))
        except Exception as exc:  # noqa: BLE001 - structured refusal
            return FacetOutcome(
                facet=Facet.EMBEDDINGS,
                state=AvailabilityState.UNAVAILABLE,
                code="HZ_WORKSPACE_EMBEDDINGS_FAILED",
                reason=f"the vector search raised {type(exc).__name__}",
                next_action="index.rebuild",
            )
        candidates: list[Candidate] = []
        for row in rows:
            location = str(row.get("location") or row.get("path") or "")
            if not location:
                continue
            try:
                ref = scope.resolve(location)
            except WorkspaceContractError:
                continue
            text = str(row.get("text") or "")
            stale = bool(generation) and str(row.get("generation", generation)) != generation
            candidates.append(
                Candidate(
                    ref=ref,
                    facet=Facet.EMBEDDINGS,
                    obj_type="file",
                    label=ref.name,
                    terms=tuple(_tokens(text)),
                    excerpt=_excerpt(text),
                    digest=str(row.get("digest") or digest_of_text(text)),
                    observed_at=str(row.get("observed_at") or "") or None,
                    index_generation=generation or str(row.get("generation") or "") or None,
                    provenance_source="derived",
                    trust="stale" if stale else "trusted",
                )
            )
        return FacetOutcome(
            facet=Facet.EMBEDDINGS, state=AvailabilityState.AVAILABLE, candidates=tuple(candidates)
        )

    return _provide


def rag_index_facet(
    index_path: object,
    *,
    facet: str = Facet.CONTENT,
    generation: str = "",
    retriever: Callable[[object], object] | None = None,
) -> FacetProvider:
    """Adapt ``li/local_retrieval.py``'s FTS5 index as a candidate generator.

    Imported inside the provider, never at module scope: the shared contract must not
    acquire a sqlite handle because someone imported ``li.workspace``.  Rows arrive with
    ``index_generation`` set and ``trust='stale'`` when the index generation is not the
    one the caller declared, so a stale index cannot hand out an actionable hit even
    before :mod:`li.workspace.freshness` applies the max-age rule -- and the ACL partition
    still runs first, because ``li.workspace.acl`` decides on the *reference*, which every
    row is resolved through before it becomes a candidate.
    """
    if facet not in FACETS:
        raise WorkspaceContractError(f"unknown facet {facet!r}")

    def _provide(query: WorkspaceQuery, scope: AclScope) -> FacetOutcome:
        factory = retriever
        if factory is None:
            from li.local_retrieval import LocalRetriever

            factory = LocalRetriever
        try:
            engine = factory(index_path)
            rows = engine.search(query.text, max(1, query.limit))
        except Exception as exc:  # noqa: BLE001 - a broken index is a refusal, not a zero
            return FacetOutcome(
                facet=facet,
                state=AvailabilityState.UNAVAILABLE,
                code="HZ_WORKSPACE_INDEX_UNREADABLE",
                reason=f"the lexical index could not be queried ({type(exc).__name__})",
                next_action="index.rebuild",
            )
        candidates: list[Candidate] = []
        skipped_refs: list[str] = []
        for row in rows:
            try:
                ref = scope.resolve(row.path)
            except WorkspaceContractError:
                skipped_refs.append(str(row.path))
                continue
            candidates.append(
                Candidate(
                    ref=ref,
                    facet=facet,
                    obj_type="file",
                    label=ref.name,
                    terms=tuple(_tokens(row.excerpt)),
                    excerpt=_excerpt(row.excerpt),
                    digest=row.content_hash or digest_of_text(row.excerpt),
                    observed_at=None,
                    index_generation=generation or row.generation or None,
                    provenance_source="derived",
                    trust="stale"
                    if generation and row.generation != generation
                    else "trusted",
                )
            )
        skipped_refs = tuple(sorted(set(skipped_refs)))
        return FacetOutcome(
            facet=facet,
            state=(
                AvailabilityState.AVAILABLE
                if not skipped_refs
                else AvailabilityState.DEGRADED
            ),
            candidates=tuple(candidates),
            skipped_refs=skipped_refs,
            code="HZ_WORKSPACE_INDEX_PATH_UNRESOLVED" if skipped_refs else "",
            reason=(
                f"{len(skipped_refs)} row(s) could not be resolved inside the declared roots"
                if skipped_refs
                else ""
            ),
        )

    return _provide


def _secret_named(key: str) -> bool:
    return secret_named(key)


def _secrets_in(text: str) -> tuple[str, ...]:
    import re

    found = re.findall(
        r"(?:password|passwd|secret|token|api[_-]?key)\s*[=:]\s*(\S+)", text, re.IGNORECASE
    )
    return tuple(value for value in found if len(value) >= 4)


# --- the service -------------------------------------------------------------


class SemanticWorkspace:
    """One OS-neutral query contract across the eight facets, ACL-first."""

    def __init__(
        self,
        *,
        providers: Mapping[str, FacetProvider] | None = None,
        listing: Listing | None = None,
        ocr: OcrFacet | None = None,
        scorer: Scorer | None = None,
        clock: Clock = utc_now,
        index_generation: str | None = None,
        index_observed_at: str | None = None,
        index_present: bool = False,
    ) -> None:
        if scorer is not None and not callable(scorer):
            raise WorkspaceContractError("scorer must be callable")
        if ocr is not None and not isinstance(ocr, OcrFacet):
            raise WorkspaceContractError("ocr must be an OcrFacet (adapter injection)")
        self._clock = clock
        self._scorer: Scorer = scorer or default_scorer
        self._listing = listing
        self._ocr = ocr
        self._index_generation = index_generation
        self._index_observed_at = index_observed_at
        self._index_present = bool(index_present)
        wired: dict[str, FacetProvider] = dict(providers or {})
        for facet in wired:
            if facet not in FACETS:
                raise WorkspaceContractError(
                    f"{facet!r} is not one of the eight §7 facets {FACETS}"
                )
        #: Facets whose *index* the composition root wired by hand.  With no index present
        #: an "AVAILABLE, nothing matched" report from one of them is the SPEC-509 lie
        #: ``li/rag/index.py`` records ("an empty index is indistinguishable from a
        #: healthy one"), so :meth:`_outcome` downgrades it to a structured refusal.
        self._index_facets = frozenset(
            facet for facet in wired if facet in (Facet.CONTENT, Facet.EMBEDDINGS)
        )
        #: One listing per search.  Four facets reading the same tree would otherwise walk
        #: and open it four times, and the §5.4 entry counts would depend on how many
        #: facets happened to be asked.
        self._memo: dict[tuple[int, int], tuple[Listed, ...]] = {}
        self._token = 0
        if listing is not None:
            wired.setdefault(
                Facet.FILENAME, listing_facet(Facet.FILENAME, self._listed, clock=clock)
            )
            wired.setdefault(
                Facet.METADATA, listing_facet(Facet.METADATA, self._listed, clock=clock)
            )
            wired.setdefault(
                Facet.CONTENT,
                listing_facet(
                    Facet.CONTENT, self._listed, clock=clock, index_generation=index_generation
                ),
            )
        wired.setdefault(Facet.OCR, self._ocr_provider)
        self._providers: Mapping[str, FacetProvider] = wired

    def _listed(self, scope: AclScope) -> tuple[Listed, ...]:
        if self._listing is None:  # pragma: no cover - guarded by the wiring above
            return ()
        key = (id(scope), self._token)
        cached = self._memo.get(key)
        if cached is None:
            cached = tuple(self._listing(scope))
            self._memo[key] = cached
        return cached

    # -- the pipeline --------------------------------------------------------

    def search(self, query: WorkspaceQuery, scope: AclScope) -> WorkspaceResult:
        """Ask the workspace.  Scope is enforced before ranking; state is always shown.

        ``scope`` is required positionally-by-type: there is no unscoped route through
        here, which is the same default-deny posture ``li/capabilities/broker.py`` keeps.
        """
        if not isinstance(query, WorkspaceQuery):
            raise WorkspaceContractError("search needs a WorkspaceQuery")
        if not isinstance(scope, AclScope):
            raise WorkspaceContractError("search needs an AclScope (ACL-first, no default)")
        now = self._clock()
        # A search is the unit of observation: one listing, one set of stamps.  Not
        # thread-safe by design -- a caller running concurrent searches gets one instance
        # each, which is also what keeps a result reproducible.
        self._token += 1
        self._memo = {}

        outcomes: dict[str, FacetOutcome] = {
            facet: self._outcome(facet, query, scope) for facet in query.facets
        }
        pool: list[Candidate] = [
            candidate for facet in query.facets for candidate in outcomes[facet].candidates
        ]
        outside_named_roots = 0
        if query.roots:
            named = set(query.roots)
            kept = [c for c in pool if c.ref.root_id in named]
            outside_named_roots = len({c.ref.wire for c in pool} - {c.ref.wire for c in kept})
            pool = kept

        # ---- ACL FIRST.  This partition is the only route to the scorer below.
        partition: AclPartition = scope.partition(pool)

        ranked: list[WorkspaceHit] = []
        for candidate in partition.permitted:
            score = float(self._scorer(candidate, query))
            if score <= 0.0:
                continue
            ranked.append(
                self._hit(
                    candidate,
                    score=score,
                    now=now,
                    exact=False,
                    max_age_seconds=query.max_age_seconds,
                )
            )

        exact_hits = self._exact_pass(query, partition, now=now)
        merged = _dedupe(exact_hits + ranked)
        merged.sort(key=lambda hit: (-hit.score, facet_rank(hit.source), hit.ref.wire, hit.digest))
        truncated = len(merged) > query.limit
        shown = merged[: query.limit]

        hits, stale, unknown_index = _split_stale(shown, require_fresh=query.require_fresh)
        index_state = index_state_of(
            self._index_observed_at,
            now=now,
            max_age_seconds=query.max_age_seconds,
            present=self._index_present,
        )
        reports = tuple(
            sorted(
                (
                    outcomes[facet].report(
                        returned=sum(1 for hit in hits if hit.source == facet),
                        denied=len(
                            {
                                decision.ref.wire
                                for decision in partition.denied
                                if decision.facet == facet
                            }
                        ),
                    )
                    for facet in query.facets
                ),
                key=lambda report: facet_rank(report.facet),
            )
        )
        # §5.4 accounting is per *entry*: three facets sharing one unreadable -- or one
        # refused -- file report **one** entry, never three, and never zero.
        unread_refs: set[str] = set()
        skipped_entry_refs: set[str] = set()
        for outcome in outcomes.values():
            unread_refs.update(outcome.unread_refs)
            skipped_entry_refs.update(outcome.skipped_refs)
        unreadable = len(unread_refs)
        skipped = len(skipped_entry_refs) + outside_named_roots
        denied_refs = {decision.ref.wire for decision in partition.denied}
        denied = len(denied_refs)
        tally: dict[str, set[str]] = {}
        for decision in partition.denied:
            bucket = tally.setdefault(decision.namespace or decision.code, set())
            bucket.add(decision.ref.wire)
        denied_by = tuple(sorted((name, len(refs)) for name, refs in tally.items()))
        fallback_used = bool(exact_hits)
        status = _status(
            reports,
            hits,
            denied=denied,
            truncated=truncated,
            stale=stale,
            unknown_index=unknown_index,
            unreadable=unreadable,
            skipped=skipped,
        )
        return WorkspaceResult(
            query_id=query.query_id,
            query_digest=query.digest(),
            status=status,
            hits=hits,
            facet_reports=reports,
            denied=denied,
            denied_by=denied_by,
            unreadable=unreadable,
            skipped=skipped,
            stale=stale,
            unknown_index=unknown_index,
            index_state=index_state,
            exact_fallback_used=fallback_used,
            exact_fallback_only=fallback_used and not any(not hit.exact for hit in hits),
            fallback_reason=_fallback_reason(index_state, self._index_present, ranked),
            truncated=truncated,
        )

    def reopen(
        self, hit: WorkspaceHit, reader: Reader, *, now: str | None = None
    ) -> Reverification:
        """The §7 gate: reopen and verify the *current* target before any effect."""
        return reverify(hit, reader=reader, now=now or self._clock())

    # -- internals -----------------------------------------------------------

    def _ocr_provider(self, query: WorkspaceQuery, scope: AclScope) -> FacetOutcome:
        probe = (self._ocr or OcrFacet(None)).probe()
        if probe.state is not AvailabilityState.AVAILABLE:
            return probe
        if self._listing is None:
            return FacetOutcome(
                facet=Facet.OCR,
                state=AvailabilityState.NOT_CHECKED,
                code=CODE_FACET_NOT_WIRED,
                reason="an OCR engine exists but no listing can supply artifacts",
                next_action="adapter.provide_listing",
            )
        return ocr_facet(self._ocr, self._listing)(query, scope)

    def _outcome(self, facet: str, query: WorkspaceQuery, scope: AclScope) -> FacetOutcome:
        provider = self._providers.get(facet)
        if not scope.permits_facet(facet):
            # A refused facet is not evaluated at all: running a backend whose results the
            # scope will discard is how a facet becomes a side channel.
            return FacetOutcome(
                facet=facet,
                state=AvailabilityState.DENIED,
                code="HZ_WORKSPACE_FACET_DENIED",
                reason=f"the {facet} facet is outside this access scope",
                owner="HEZ",
                next_action="authority.grant",
            )
        if provider is None:
            return FacetOutcome(
                facet=facet,
                state=AvailabilityState.NOT_CHECKED,
                code=CODE_FACET_NOT_WIRED,
                reason=f"no {facet} backend is wired on this host",
                next_action="adapter.provide_backend",
            )
        try:
            outcome = provider(query, scope)
        except Exception as exc:  # noqa: BLE001 - a raising facet becomes a structured state
            return FacetOutcome(
                facet=facet,
                state=AvailabilityState.UNAVAILABLE,
                code=CODE_FACET_BACKEND_FAILED,
                reason=f"the {facet} backend raised {type(exc).__name__}",
                next_action="adapter.retry_backend",
            )
        if not isinstance(outcome, FacetOutcome):
            return FacetOutcome(
                facet=facet,
                state=AvailabilityState.UNAVAILABLE,
                code=CODE_FACET_BACKEND_FAILED,
                reason=f"the {facet} backend returned {type(outcome).__name__}",
                next_action="adapter.fix_backend",
            )
        if outcome.facet != facet:
            return FacetOutcome(
                facet=facet,
                state=AvailabilityState.UNAVAILABLE,
                code=CODE_FACET_BACKEND_FAILED,
                reason=f"the {facet} backend reported facet {outcome.facet!r}",
                next_action="adapter.fix_backend",
            )
        if (
            not self._index_present
            and facet in self._index_facets
            and outcome.state is AvailabilityState.AVAILABLE
            and not outcome.candidates
        ):
            # An empty index and a healthy one look identical from a zero-length result
            # list -- the failure ``li/rag/index.py::Index.save`` refuses to write for
            # (SPEC 509).  With no index declared, this facet's zero is reported as what
            # it may be: an absent index, not an answered query.
            return FacetOutcome(
                facet=facet,
                state=AvailabilityState.UNAVAILABLE,
                code="HZ_WORKSPACE_INDEX_ABSENT",
                reason=(
                    f"the {facet} backend reported no candidates and no index generation "
                    "is declared, so emptiness cannot be distinguished from absence"
                ),
                next_action="index.build",
            )
        return outcome

    def _exact_pass(
        self, query: WorkspaceQuery, partition: AclPartition, *, now: str
    ) -> list[WorkspaceHit]:
        """Deterministic exact search over the *permitted* pool, with no index in sight.

        Needles are the query text plus every named target, each normalized the same way
        (:func:`li.workspace.fallback.normalize_text`).  That is what makes "the index is
        gone and the file is still findable" a property of the code rather than a hope.
        """
        needles = [query.text]
        for target in query.targets:
            needles.extend((target.wire, target.relative, target.name))
        found: list[Candidate] = []
        seen: set[str] = set()
        for needle in needles:
            for candidate in exact_scan(needle, partition.permitted, limit=query.limit):
                if candidate.key in seen:
                    continue
                seen.add(candidate.key)
                found.append(candidate)
        return [
            self._hit(candidate, score=EXACT_SCORE, now=now, exact=True) for candidate in found
        ]

    def _hit(
        self,
        candidate: Candidate,
        *,
        score: float,
        now: str,
        exact: bool,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    ) -> WorkspaceHit:
        observed_at = _stamp(candidate.observed_at, now)
        # One clock decides, twice: the record's own age, and the age of the index
        # generation it came from.  The worse of the two is the hit's state, so a record
        # inside an aged generation can never be shown to a caller as current -- and a live
        # (non-index) observation is unaffected by an index that happens to be stale.
        # This is keyed on the *source* of the data, not on whether the comparison was
        # exact: matching an index snapshot exactly is still matching a snapshot.
        state = index_state_of(observed_at, now=now, max_age_seconds=max_age_seconds)
        if candidate.index_generation not in (None, LIVE_GENERATION):
            generation_state = index_state_of(
                self._index_observed_at,
                now=now,
                max_age_seconds=max_age_seconds,
                present=self._index_present,
            )
            state = _worse_state(state, generation_state)
        freshness = Freshness(
            state=state,
            observed_at=observed_at,
            age_seconds=_age_seconds(observed_at, now),
            trust=candidate.trust,
        )
        digest = candidate.digest or digest_of_record(candidate.facet, candidate.label)
        return WorkspaceHit(
            ref=candidate.ref,
            source=candidate.facet,
            provenance=make_provenance(
                candidate.ref,
                digest=digest,
                observed_at=observed_at,
                trust=candidate.trust,
                source=candidate.provenance_source,
            ),
            index_state=state,
            freshness=freshness,
            observed_at=observed_at,
            digest=digest,
            trust=candidate.trust,
            label=candidate.label,
            excerpt=candidate.excerpt,
            score=score,
            exact=exact,
        )


def default_scorer(candidate: Candidate, query: WorkspaceQuery) -> float:
    """Deterministic term-overlap rank: the floor under the lane, not the retrieval.

    ``li/rag/index.py``'s BM25 (and ``li/local_retrieval.py``'s FTS5) are the real ranking
    engines and are adapted by :func:`rag_index_facet` / an injected provider; this scorer
    is what runs over live listing candidates, where re-implementing BM25 over a handful
    of in-memory terms would only add a second thing to keep honest.
    """
    query_terms = set(_tokens(query.text))
    if not query_terms:
        return 0.0
    here = set(candidate.terms)
    overlap = len(query_terms & here)
    if overlap == 0:
        return 0.0
    name_bonus = 1.0 if query_terms & set(_tokens(candidate.label)) else 0.0
    folded = normalize_text(query.text)
    exact_bonus = 2.0 if folded and folded == candidate.ref.fold else 0.0
    return float(overlap) + name_bonus + exact_bonus


#: The same function under the name the retrieval docs use.
lexical_scorer = default_scorer


#: How far from current a state is, for combining a record's age with its generation's.
#: ``stale`` and ``unknown`` are equally unusable; ``unknown`` sorts last because an
#: unprovable age is the weaker claim of the two.
_STATE_DISTANCE: dict[IndexState, int] = {
    IndexState.FRESH: 0,
    IndexState.STALE: 1,
    IndexState.UNKNOWN: 2,
}


def _worse_state(*states: IndexState) -> IndexState:
    """The least current of several index states -- how a hit inherits both clocks."""
    return max(states, key=lambda state: _STATE_DISTANCE[state])


def _split_stale(
    hits: Sequence[WorkspaceHit], *, require_fresh: bool
) -> tuple[tuple[WorkspaceHit, ...], int, int]:
    stale = sum(1 for hit in hits if hit.index_state is IndexState.STALE)
    unknown = sum(1 for hit in hits if hit.index_state is IndexState.UNKNOWN)
    if not require_fresh:
        return tuple(hits), stale, unknown
    return tuple(hit for hit in hits if hit.usable_for_action), stale, unknown


def _dedupe(hits: Sequence[WorkspaceHit]) -> list[WorkspaceHit]:
    """First occurrence wins, and exact hits are passed in first by the caller."""
    seen: set[tuple[str, str, str]] = set()
    out: list[WorkspaceHit] = []
    for hit in hits:
        key = (hit.ref.wire, hit.source, hit.digest)
        if key in seen:
            continue
        seen.add(key)
        out.append(hit)
    return out


def _status(
    reports: Sequence[FacetReport],
    hits: Sequence[WorkspaceHit],
    *,
    denied: int,
    truncated: bool,
    stale: int,
    unknown_index: int,
    unreadable: int,
    skipped: int,
) -> str:
    if not reports:
        return "REFUSED"
    non_success = [r for r in reports if r.state.value in NON_SUCCESS_STATES]
    if not hits and len(non_success) == len(reports):
        return "REFUSED"
    partial = (
        bool(non_success)
        or bool(denied)
        or bool(truncated)
        or bool(stale)
        or bool(unknown_index)
        or bool(unreadable)
        or bool(skipped)
        or any(r.state is AvailabilityState.DEGRADED for r in reports)
    )
    return "PARTIAL" if partial else "COMPLETE"


def _fallback_reason(index_state: IndexState, index_present: bool, ranked: Sequence[WorkspaceHit]) -> str:
    from li.workspace.fallback import (
        REASON_ALWAYS_ON,
        REASON_INDEX_ABSENT,
        REASON_INDEX_EMPTY,
        REASON_INDEX_STALE,
    )

    if not index_present:
        return REASON_INDEX_ABSENT
    if index_state is IndexState.STALE:
        return REASON_INDEX_STALE
    if index_state is IndexState.UNKNOWN:
        return REASON_INDEX_EMPTY
    return REASON_ALWAYS_ON
