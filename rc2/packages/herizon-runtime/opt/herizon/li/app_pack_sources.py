"""Canonical application/artifact identity, source-trust records and deterministic
composition for the Herizon App Packs vNext layer.

This module is the single resolver that turns an Essential Desktop, a shared
capability pack, or a profession preset into a deterministic, de-duplicated
selection of unique applications and their exact package/source selections. It
is deliberately free of Qt, APT and host side effects: every entry point here
either validates data or builds a read-only plan. Installation effects live in
``li.app_packs`` which imports this module (there is no import cycle because
this module never imports ``li.app_packs``; it reads the catalog JSON directly).

The frozen Debian selections (``entries``/``packs``/``selection_count``) are a
byte-pinned contract tested by the read-only suites; the vNext layer is purely
additive. One canonical identity per application is enforced here: the Debian
package link must reference an existing catalog entry (offline-installable), or
be recorded honestly as a build prerequisite / verification-required source that
this layer will never present as an offline-installable artifact.
"""

from __future__ import annotations

import json
import hashlib
import re
from pathlib import Path
from typing import Any, Callable

try:
    from li.app_data_paths import (default_asset_path, INSTALLED_CATALOG_PATH,
        INSTALLED_LOCK_PATH, INSTALLED_EXTENSIONS_PATH)
except ImportError:  # flat deployment import surface
    from app_data_paths import (default_asset_path, INSTALLED_CATALOG_PATH,
        INSTALLED_LOCK_PATH, INSTALLED_EXTENSIONS_PATH)


CATALOG_PATH = Path(__file__).resolve().parents[1] / "os_image" / "app_catalog.json"
LOCK_PATH = Path(__file__).resolve().parents[1] / "os_image" / "app_sources.lock.json"
SOURCE_VNEXT_CATALOG_PATH = Path(__file__).resolve().parents[1] / "app-packs" / "vnext-catalog.json"
CAPTURED_CATALOG_PATH = Path(__file__).resolve().parents[1] / "app-packs" / "catalog.json"
SOURCE_LOCK_PATH = Path(__file__).resolve().parents[1] / "app-packs" / "app_sources.lock.json"
# The additive managed-debian extension manifest the build stage publishes beside the
# catalog. It never edits the catalog: it only proves which extra Debian packages exist.
EXTENSION_MANIFEST_PATH = (Path(__file__).resolve().parents[1] / "os_image"
                          / "app-pack-extensions.json")

VNEXT_SCHEMA_VERSION = 1
LOCK_SCHEMA_VERSION = 1
EXTENSION_MANIFEST_SCHEMA = "herizon/app-pack-extension-manifest/v1"

# The four source tiers from the research's packaging strategy.
TIERS = ("debian", "flatpak", "upstream", "fetch")
# User-facing applications are distinguished from supporting dependencies.
ROLES = ("application", "dependency")
# Closed install-status vocabulary. Only OFFLINE_DEBIAN may yield an offline
# install token; every other status is explicitly NOT an offline closure.
STATUS_OFFLINE_DEBIAN = "offline-debian"
STATUS_BUILD_PREREQUISITE = "build-prerequisite"
STATUS_VERIFICATION_REQUIRED = "verification-required"
STATUS_REFERENCE_ONLY = "reference-only"
STATUS_DOWNLOAD_ONLY = "download-only"
INSTALL_STATUSES = (
    STATUS_OFFLINE_DEBIAN, STATUS_BUILD_PREREQUISITE, STATUS_VERIFICATION_REQUIRED,
    STATUS_REFERENCE_ONLY, STATUS_DOWNLOAD_ONLY,
)
# Closure accounting never blends measured and unknown bytes.
CLOSURE_STATES = ("measured", "declared", "unknown")

_ID = re.compile(r"^[a-z0-9][a-z0-9+._-]*$")
_PACKAGE = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")
_ARCHITECTURE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
# Honest-refusal guards: no latest URLs, no shell-piped install, no
# testing/unstable Debian dependencies, http is refused.
_FORBIDDEN_SUBSTRINGS = ("curl", "wget", "|sh", "| sh", "|bash", "| bash")
_FORBIDDEN_LOWER_TOKENS = {"latest", "stable-current", "rolling"}
_FORBIDDEN_SUITES = {"testing", "unstable", "sid", "experimental", "trixie/testing", "trixie/unstable"}


class AppPackSourcesError(ValueError):
    """A catalog/lock schema, identity, reference, graph or trust violation."""


class CompositionError(AppPackSourcesError):
    """A deterministic composition could not be resolved safely."""


class ResolutionRefusal(AppPackSourcesError):
    """A selection was refused before any effect (source trust, pin, closure, arch)."""


# ---------------------------------------------------------------------------
# JSON loading (independent of li.app_packs to avoid an import cycle)
# ---------------------------------------------------------------------------


def _read_json(path: str | Path, label: str) -> dict[str, Any]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise AppPackSourcesError(f"{label} is missing: {path}") from None
    except OSError as exc:
        raise AppPackSourcesError(f"{label} could not be read: {path}") from exc
    try:
        data = json.loads(text)
    except (ValueError, UnicodeDecodeError) as exc:
        raise AppPackSourcesError(f"{label} is not valid JSON: {path}") from exc
    if not isinstance(data, dict):
        raise AppPackSourcesError(f"{label} must be a JSON object")
    return data


def catalog_debian_names(catalog: dict[str, Any]) -> set[str]:
    """The exact set of Debian binary package names that are offline-installable."""
    entries = catalog.get("entries")
    if not isinstance(entries, list):
        raise AppPackSourcesError("catalog entries are required")
    names: set[str] = set()
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            names.add(entry["name"])
    return names


def catalog_debian_packs(catalog: dict[str, Any]) -> dict[str, str]:
    """Map each offline-installable Debian package name to its catalog pack."""
    mapping: dict[str, str] = {}
    for entry in catalog.get("entries", []):
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            mapping[entry["name"]] = entry.get("pack")
    return mapping


def load_sources_lock(path: str | Path | None = None) -> dict[str, Any]:
    """Load and schema-validate the source/trust lock (no network, no effects)."""
    selected = default_asset_path((SOURCE_LOCK_PATH, LOCK_PATH), INSTALLED_LOCK_PATH) if path is None else path
    data = _read_json(selected, "app sources lock")
    if data.get("schema_version") != LOCK_SCHEMA_VERSION:
        raise AppPackSourcesError("unsupported app sources lock schema")
    records = data.get("records")
    if not isinstance(records, list) or not records:
        raise AppPackSourcesError("app sources lock must contain records")
    seen_ids: set[tuple[str, str]] = set()
    for record in records:
        _validate_source_record(record, seen_ids)
    return data


def _validate_source_record(record: Any, seen_ids: set[tuple[str, str]]) -> None:
    if not isinstance(record, dict):
        raise AppPackSourcesError("app source record must be an object")
    rid = record.get("id")
    tier = record.get("tier")
    if not isinstance(rid, str) or not _ID.fullmatch(rid):
        raise AppPackSourcesError("app source record needs a canonical id")
    if tier not in TIERS:
        raise AppPackSourcesError(f"app source {rid}: unknown tier {tier!r}")
    key = (tier, rid)
    if key in seen_ids:
        raise AppPackSourcesError(f"duplicate source record identity: {tier}/{rid}")
    seen_ids.add(key)
    status = record.get("install_status")
    if status not in INSTALL_STATUSES:
        raise AppPackSourcesError(f"app source {rid}: unknown install_status {status!r}")

    # A Debian package link must be a valid package name.
    pkg = record.get("debian_package")
    if pkg is not None and (not isinstance(pkg, str) or not _PACKAGE.fullmatch(pkg)):
        raise AppPackSourcesError(f"app source {rid}: invalid debian package link {pkg!r}")

    # Architecture must be recorded (never assumed).
    arch = record.get("architecture")
    if arch is not None and not (isinstance(arch, str) and _ARCHITECTURE.fullmatch(arch)):
        raise AppPackSourcesError(f"app source {rid}: invalid architecture {arch!r}")

    # Closure accounting: measured requires int bytes; unknown forbids a byte count.
    state = record.get("closure_state", "unknown")
    if state not in CLOSURE_STATES:
        raise AppPackSourcesError(f"app source {rid}: unknown closure_state {state!r}")
    size = record.get("closure_bytes")
    if state in ("measured", "declared"):
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise AppPackSourcesError(f"app source {rid}: {state} closure needs an integer closure_bytes")
    elif size is not None:
        raise AppPackSourcesError(f"app source {rid}: unknown closure must not carry closure_bytes")

    # License + provenance must be named; provenance must not smuggle forbidden routes.
    if not isinstance(record.get("license"), str) or not record["license"].strip():
        raise AppPackSourcesError(f"app source {rid}: license must be named")
    _check_provenance(rid, record.get("provenance"))
    _check_update_route(rid, record.get("update_route"))
    if not isinstance(record.get("limitations"), str):
        raise AppPackSourcesError(f"app source {rid}: limitations must be recorded")

    # Trust rules per install_status.
    version = record.get("version")
    commit = record.get("commit")
    sha256 = record.get("sha256")
    if status == STATUS_OFFLINE_DEBIAN:
        if tier != "debian" or not isinstance(pkg, str):
            raise AppPackSourcesError(f"app source {rid}: offline-debian must be a debian package link")
    elif status == STATUS_BUILD_PREREQUISITE:
        if state != "unknown" or size is not None:
            raise AppPackSourcesError(f"app source {rid}: build-prerequisite closure is unmeasured")
    elif status == STATUS_VERIFICATION_REQUIRED:
        # Pinned intent, but NOT an offline closure until a real hash/commit and
        # measured closure exist. It must never be presented as installable.
        if tier == "debian":
            raise AppPackSourcesError(f"app source {rid}: verification-required is for non-Debian tiers")
        if sha256 is not None and not isinstance(sha256, str):
            raise AppPackSourcesError(f"app source {rid}: sha256 must be null or a digest string")
    elif status in (STATUS_REFERENCE_ONLY, STATUS_DOWNLOAD_ONLY):
        if record.get("owner") is None and status == STATUS_REFERENCE_ONLY:
            raise AppPackSourcesError(f"app source {rid}: reference-only must name its owning record")


def _check_provenance(rid: str, provenance: Any) -> None:
    if not isinstance(provenance, str) or not provenance.strip():
        raise AppPackSourcesError(f"app source {rid}: provenance must be recorded")
    lowered = provenance.lower()
    if any(marker in lowered for marker in _FORBIDDEN_SUBSTRINGS):
        raise AppPackSourcesError(f"app source {rid}: provenance must not use curl/wget or a piped shell")
    if "http://" in lowered:
        raise AppPackSourcesError(f"app source {rid}: provenance must be https-only")
    if any(f"/{token}" in lowered or f" {token}" in lowered for token in _FORBIDDEN_LOWER_TOKENS):
        raise AppPackSourcesError(f"app source {rid}: provenance must not use an unversioned 'latest' route")


def _check_update_route(rid: str, route: Any) -> None:
    if route is None:
        raise AppPackSourcesError(f"app source {rid}: update_route must be recorded")
    lowered = str(route).lower()
    if any(token in lowered for token in _FORBIDDEN_SUITES):
        raise AppPackSourcesError(f"app source {rid}: update_route must not track Debian testing/unstable/sid")


# ---------------------------------------------------------------------------
# vNext catalog section: schema, identity, references, graph cycles
# ---------------------------------------------------------------------------


def load_catalog_with_vnext(path: str | Path | None = None) -> dict[str, Any]:
    selected = default_asset_path((SOURCE_VNEXT_CATALOG_PATH, CATALOG_PATH, CAPTURED_CATALOG_PATH), INSTALLED_CATALOG_PATH) if path is None else path
    catalog = _read_json(selected, "app catalog")
    _validate_vnext(catalog)
    return catalog


def _validate_vnext(catalog: dict[str, Any]) -> dict[str, Any]:
    if catalog.get("schema_version") != 1:
        raise AppPackSourcesError("catalog schema_version must remain 1")
    vnext = catalog.get("vnext")
    if not isinstance(vnext, dict):
        raise AppPackSourcesError("catalog vnext section is required")
    if vnext.get("schema_version") != VNEXT_SCHEMA_VERSION:
        raise AppPackSourcesError("unsupported vnext schema_version")

    applications = vnext.get("applications")
    if not isinstance(applications, list) or not applications:
        raise AppPackSourcesError("vnext.applications must be a non-empty list")

    app_ids: set[str] = set()
    ids_by_app: dict[str, dict[str, Any]] = {}
    for app in applications:
        if not isinstance(app, dict):
            raise AppPackSourcesError("vnext application must be an object")
        aid = app.get("id")
        if not isinstance(aid, str) or not _ID.fullmatch(aid):
            raise AppPackSourcesError(f"invalid application id: {aid!r}")
        if aid in app_ids:
            raise AppPackSourcesError(f"duplicate application identity: {aid}")
        app_ids.add(aid)
        ids_by_app[aid] = app
        if app.get("role") not in ROLES:
            raise AppPackSourcesError(f"application {aid}: role must be application or dependency")
        tiers = app.get("tiers")
        if not isinstance(tiers, list) or not tiers or not all(t in TIERS for t in tiers):
            raise AppPackSourcesError(f"application {aid}: tiers must be a non-empty subset of {TIERS}")

    # Identity <-> Debian entries: an offline-debian link must reference a real catalog entry.
    debian_names = catalog_debian_names(catalog)
    for aid, app in ids_by_app.items():
        pkg = app.get("debian_package")
        if app.get("install_status") == STATUS_OFFLINE_DEBIAN:
            if not isinstance(pkg, str) or pkg not in debian_names:
                raise AppPackSourcesError(
                    f"application {aid}: offline-debian must reference an existing catalog package")
        elif pkg is not None and pkg in debian_names and app.get("install_status") == STATUS_BUILD_PREREQUISITE:
            raise AppPackSourcesError(
                f"application {aid}: {pkg} is already in the frozen closure; use offline-debian")

    capabilities = _index_named(vnext.get("capabilities"), "capabilities")
    professions = _index_named(vnext.get("professions"), "professions")

    # Every capability/profession reference must resolve to a known identity.
    for cid, cap in capabilities.items():
        _require_subset(cap.get("applications", []), app_ids, f"capability {cid} application")
        _require_subset(cap.get("capabilities", []), set(capabilities), f"capability {cid} child capability")
    for pid, prof in professions.items():
        _require_subset(prof.get("capabilities", []), set(capabilities), f"profession {pid} capability")
        _require_subset(prof.get("applications", []), app_ids, f"profession {pid} application")

    # Cycle detection over capability -> capability composition.
    _detect_capability_cycles(capabilities)

    # Editor alternatives: exactly one default, hardware-gated options flagged,
    # and every option is a known application identity.
    editors = vnext.get("editor_alternatives", {})
    if isinstance(editors, dict):
        options = set(editors.get("options", []))
        _require_subset(options, app_ids, "editor alternative")
        default = editors.get("default")
        if default is not None:
            if default not in options:
                raise AppPackSourcesError("editor default must be one of its options")
            gated = set(editors.get("requires_compatible_hardware", []))
            if default in gated:
                raise AppPackSourcesError("a hardware-gated editor may not be the unconditional default")

    # Essential desktop references and exclusions.
    essential = vnext.get("essential_desktop", {})
    if isinstance(essential, dict):
        _require_subset(essential.get("applications", []), app_ids, "essential application")
        _require_subset(essential.get("accessibility_baseline", []), app_ids, "accessibility baseline application")
        _require_subset(essential.get("explicitly_not_installed", []), app_ids, "essential exclusion")
    return vnext


def _index_named(items: Any, label: str) -> dict[str, dict[str, Any]]:
    if not isinstance(items, list) or not items:
        raise AppPackSourcesError(f"vnext.{label} must be a non-empty list")
    index: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            raise AppPackSourcesError(f"vnext.{label} entry must be an object")
        iid = item.get("id")
        if not isinstance(iid, str) or not _ID.fullmatch(iid):
            raise AppPackSourcesError(f"vnext.{label} invalid id: {iid!r}")
        if iid in index:
            raise AppPackSourcesError(f"duplicate vnext.{label} id: {iid}")
        index[iid] = item
    return index


def _require_subset(members: Any, allowed: set[str], label: str) -> None:
    if isinstance(members, (set, frozenset)):
        members = list(members)
    if not isinstance(members, list):
        raise AppPackSourcesError(f"{label} list must be an array")
    for member in members:
        if member not in allowed:
            raise AppPackSourcesError(f"unresolved {label}: {member!r}")


def _detect_capability_cycles(capabilities: dict[str, dict[str, Any]]) -> None:
    UNSEEN, STACK, DONE = 0, 1, 2
    state = {cid: UNSEEN for cid in capabilities}

    def visit(cid: str) -> None:
        if state[cid] == DONE:
            return
        if state[cid] == STACK:
            raise AppPackSourcesError(f"capability composition cycle detected at: {cid}")
        state[cid] = STACK
        for child in capabilities[cid].get("capabilities", []):
            visit(child)
        state[cid] = DONE

    for cid in capabilities:
        visit(cid)


# ---------------------------------------------------------------------------
# Deterministic composition + resolution
# ---------------------------------------------------------------------------


class Resolver:
    """Validates the vNext catalog + source lock together and resolves selections.

    ``frozen_versions`` is the ``{(pack, package): version}`` table supplied by
    ``li.app_packs.load_frozen_versions``; the resolver emits an offline install
    token only when an application's Debian package is present in BOTH the
    catalog entries and that frozen table. Anything else is reported honestly as
    a build prerequisite or verification-required source, never an offline claim.
    """

    def __init__(self, catalog: dict[str, Any], lock: dict[str, Any],
                 frozen_versions: dict[tuple[str, str], str] | None = None,
                 *, host_architecture: str | None = None,
                 extensions: dict[str, dict[str, Any]] | None = None):
        self.catalog = catalog
        self.vnext = _validate_vnext(catalog)
        self.applications: dict[str, dict[str, Any]] = {
            app["id"]: app for app in self.vnext["applications"]
        }
        self.capabilities: dict[str, dict[str, Any]] = {
            cap["id"]: cap for cap in self.vnext.get("capabilities", [])
        }
        self.professions: dict[str, dict[str, Any]] = {
            pro["id"]: pro for pro in self.vnext.get("professions", [])
        }
        self.records: dict[tuple[str, str], dict[str, Any]] = {
            (rec["tier"], rec["id"]): rec for rec in lock["records"]
        }
        self.frozen_versions = dict(frozen_versions or {})
        # ``extensions`` maps a canonical application id to one already-validated
        # managed-debian record. Empty by default, so a plan without an installed
        # extension manifest is byte-identical to the frozen vNext behaviour.
        self.extensions = dict(extensions or {})
        self.debian_names = catalog_debian_names(catalog)
        self.debian_packs = catalog_debian_packs(catalog)
        self.host_architecture = host_architecture

    # -- lock lookup with trust enforcement ----------------------------------

    def source_record(self, aid: str) -> dict[str, Any] | None:
        app = self.applications.get(aid)
        if app is None:
            raise CompositionError(f"unknown application id: {aid}")
        for tier in app.get("tiers", []):
            rec = self.records.get((tier, aid))
            if rec is not None:
                return rec
        return None

    def architecture_supports(self, rec: dict[str, Any]) -> bool:
        """True only for a record whose architecture this host can actually carry."""
        arch = rec.get("architecture")
        if arch in (None, "all"):
            return True
        if self.host_architecture is None:
            # Without a declared host architecture nothing may be claimed offline.
            return False
        return arch == self.host_architecture

    # -- composition expansion ----------------------------------------------

    def _expand_capability(self, cid: str, path: tuple[str, ...] = ()) -> set[str]:
        """Expand a capability to its unique application ids.

        ``path`` is the capability-id chain currently being expanded, so a real
        capability->capability cycle is refused deterministically while a shared
        child capability (a diamond) is simply de-duplicated. A profession id is
        never part of this path, so a profession may share a name with one of the
        capabilities it composes.
        """
        if cid in path:
            raise CompositionError(f"capability composition cycle detected at: {cid}")
        cap = self.capabilities.get(cid)
        if cap is None:
            raise CompositionError(f"unknown capability id: {cid}")
        apps = set(cap.get("applications", []))
        for child in cap.get("capabilities", []):
            apps |= self._expand_capability(child, path + (cid,))
        return apps

    def _expand_profession(self, pid: str) -> tuple[set[str], dict[str, Any]]:
        prof = self.professions.get(pid)
        if prof is None:
            raise CompositionError(f"unknown profession id: {pid}")
        apps: set[str] = set(prof.get("applications", []))
        for cid in prof.get("capabilities", []):
            apps |= self._expand_capability(cid)
        return apps, prof

    # -- editor selection ----------------------------------------------------

    def select_editor(self, aid_hint: str | None, *, hardware: dict[str, Any] | None,
                      refusals: list[str]) -> str | None:
        editors = self.vnext.get("editor_alternatives", {})
        if not isinstance(editors, dict):
            return None
        options = set(editors.get("options", []))
        if not options:
            return None
        gated = set(editors.get("requires_compatible_hardware", []))
        hardware = hardware or {}
        if aid_hint is None:
            default = editors.get("default")
            if default in gated and not hardware.get("vulkan_compatible", False):
                # Never default to a hardware-gated editor on unknown hardware.
                default = editors.get("fallback_default", default)
            return default
        if aid_hint not in options:
            raise CompositionError(f"editor {aid_hint} is not an allowed alternative")
        if aid_hint in gated and not hardware.get("vulkan_compatible", False):
            fallback = editors.get("fallback_default", editors.get("default"))
            refusals.append(
                f"editor {aid_hint} needs compatible Vulkan graphics; not selected on this host "
                f"(falling back to {fallback}); it is never an unconditional default")
            return fallback
        return aid_hint

    def _choose_editor(self, editor_hint: str | None, declared: set[str], *,
                       hardware: dict[str, Any], refusals: list[str]) -> str | None:
        """One editor, chosen from the selection's own declared set unless asked for.

        An explicit hint still goes through :meth:`select_editor`, so a hardware-gated
        editor cannot be forced onto incompatible graphics and an unknown name is still
        a hard refusal. Without a hint the default is used only when the selection
        already contains it; otherwise the group's own declared fallback is used, and
        only the selection's own editors are ever candidates - never an injection.
        """
        editors = self.vnext.get("editor_alternatives", {})
        if not isinstance(editors, dict):
            return None
        options = set(editors.get("options", []))
        if editor_hint is not None:
            return self.select_editor(editor_hint, hardware=hardware, refusals=refusals)
        if not options or not declared:
            return None
        gated = set(editors.get("requires_compatible_hardware", []))
        vulkan = bool((hardware or {}).get("vulkan_compatible", False))
        default = editors.get("default")
        fallback = editors.get("fallback_default")
        for candidate in (default, fallback):
            if candidate in declared and candidate not in (gated - {None} if not vulkan else set()):
                if candidate not in gated or vulkan:
                    return candidate
        safe = sorted(item for item in declared if item not in gated or vulkan)
        if not safe:
            refusals.append(
                "every editor in this selection needs compatible Vulkan graphics; none is "
                "selected on this host")
            return None
        return safe[0]

    # -- migration -----------------------------------------------------------

    def migration_map(self) -> list[dict[str, Any]]:
        return list(self.vnext.get("migration_map", []))

    def _apply_migration(self, apps: set[str], *, to_capability: bool) -> tuple[set[str], list[dict[str, Any]]]:
        """Reclassify 'remove from default' as 'outside default' (never delete)."""
        applied: list[dict[str, Any]] = []
        excluded_defaults: set[str] = set()
        for rule in self.migration_map():
            frm = rule.get("from")
            if frm in apps:
                excluded_defaults.add(frm)
                applied.append(rule)
        return apps, applied  # the frozen package identity stays; defaults are controlled separately

    # -- public resolution entry points --------------------------------------

    def resolve(self, kind: str, ident: str, *, selections: dict[str, Any] | None = None) -> dict[str, Any]:
        selections = selections or {}
        hardware = selections.get("hardware", {})
        chosen_editor = selections.get("editor")
        if kind == "essential":
            apps = set(self.vnext["essential_desktop"]["applications"]) | set(
                self.vnext["essential_desktop"].get("accessibility_baseline", []))
            exclusions = set(self.vnext["essential_desktop"].get("explicitly_not_installed", []))
            meta_label = self.vnext.get("essential_desktop", {}).get("label", "Herizon Essential Desktop")
        elif kind == "capability":
            apps = self._expand_capability(ident, ())
            exclusions = set()
            meta_label = self.capabilities.get(ident, {}).get("label", ident)
        elif kind == "profession":
            apps, prof = self._expand_profession(ident)
            apps |= set(self.vnext["essential_desktop"]["applications"])
            apps |= set(self.vnext["essential_desktop"].get("accessibility_baseline", []))
            exclusions = set()
            meta_label = prof.get("label", ident)
            chosen_editor = chosen_editor or prof.get("editor")
        else:
            raise CompositionError(f"unknown composition kind: {kind!r}")

        return self._build_plan(kind, ident, meta_label, apps, exclusions,
                                hardware=hardware, editor_hint=chosen_editor)

    def _build_plan(self, kind: str, ident: str, label: str, apps: set[str],
                    exclusions: set[str], *, hardware: dict[str, Any],
                    editor_hint: str | None) -> dict[str, Any]:
        if kind == "essential":
            leaked = apps & exclusions
            if leaked:
                raise CompositionError(
                    "essential desktop must exclude " + ", ".join(sorted(leaked)))

        refusals: list[str] = []
        editor_group = self.vnext.get("editor_alternatives", {})
        options = set(editor_group.get("options", [])) if isinstance(editor_group, dict) else set()
        # An editor is chosen only where the selection actually involves one, or where
        # the caller explicitly picked one. Essential Desktop and an unrelated capability
        # never gain an IDE they did not declare.
        declared_editors = apps & options
        if editor_hint is not None or declared_editors:
            editor_selected = self._choose_editor(editor_hint, declared_editors,
                                                  hardware=hardware, refusals=refusals)
        else:
            editor_selected = None
        if editor_selected is not None and isinstance(editor_group, dict):
            for other in options:
                if other != editor_selected:
                    apps.discard(other)  # exactly one editor in any selection
            apps.add(editor_selected)

        apps = {a for a in apps if a in self.applications}
        apps = apps - {a for a in exclusions if kind == "essential"}

        applications: list[str] = []
        dependencies: list[str] = []
        for aid in sorted(apps):
            app = self.applications[aid]
            (applications if app.get("role") == "application" else dependencies).append(aid)

        offline_tokens: dict[str, list[str]] = {}
        offline_packages: list[str] = []
        managed_tokens: dict[str, list[str]] = {}
        managed_packages: list[str] = []
        managed_records: list[dict[str, Any]] = []
        build_prerequisite: list[dict[str, Any]] = []
        verification_required: list[dict[str, Any]] = []
        reference_only: list[dict[str, Any]] = []
        download_only: list[dict[str, Any]] = []
        optional_online: list[dict[str, Any]] = []
        sizes = {"measured_bytes": 0, "declared_bytes": 0, "unknown_count": 0,
                 "measured": [], "declared": [], "unknown": []}

        for aid in sorted(applications + dependencies):
            app = self.applications[aid]
            status = app.get("install_status")
            pkg = app.get("debian_package")
            managed = self.extensions.get(aid)
            if (managed is not None and status in (STATUS_BUILD_PREREQUISITE,
                                                   STATUS_VERIFICATION_REQUIRED)
                    and self.architecture_supports(managed)):
                # A validated managed-debian closure converts exactly this row and no
                # other: the identity, version, architecture and digest were checked
                # against the catalog, the source lock and the signed index first.
                pack = managed["pack"]
                token = f"{managed['package']}={managed['version']}"
                managed_packages.append(managed["package"])
                managed_tokens.setdefault(pack, [])
                if token not in managed_tokens[pack]:
                    managed_tokens[pack].append(token)
                managed_records.append({
                    "id": aid, "package": managed["package"], "version": managed["version"],
                    "architecture": managed["architecture"], "pack": pack,
                    "sha256": managed["sha256"], "bytes": managed["bytes"],
                    "license": managed["license"]["spdx"], "depends": managed["depends"],
                    "install_kind": managed["install_kind"], "source_kind": managed["source_kind"],
                    "upstream_version": managed["upstream_version"],
                    "source_sha256": managed["source_sha256"],
                    "source_url": managed["source_url"],
                    "expected_executable": managed["expected_executable"],
                    "previous_status": status})
                sizes["measured_bytes"] += int(managed["bytes"])
                sizes["measured"].append(aid)
                continue
            if status == STATUS_OFFLINE_DEBIAN:
                pack = self.debian_packs.get(pkg)
                version = self.frozen_versions.get((pack, pkg)) if pack else None
                if version is None:
                    # Referenced as offline but absent from the frozen table -> refuse.
                    refusals.append(f"{aid}: package {pkg} is not pinned in the frozen versions table")
                    continue
                offline_packages.append(pkg)
                offline_tokens.setdefault(pack, [])
                token = f"{pkg}={version}"
                if token not in offline_tokens[pack]:
                    offline_tokens[pack].append(token)
                self._accumulate_size(app, aid, sizes)
            elif status == STATUS_BUILD_PREREQUISITE:
                build_prerequisite.append({"id": aid, "debian_package": pkg,
                                           "reason": app.get("prerequisite_reason",
                                                  "not in the current frozen offline closure")})
                self._accumulate_size(app, aid, sizes)
            elif status == STATUS_VERIFICATION_REQUIRED:
                rec = self.source_record(aid) or {}
                evidence = rec.get("evidence") or {}
                declared = evidence.get("asset_bytes_declared")
                measured = evidence.get("artifact_bytes_measured")
                entry = {"id": aid, "tier": app["tiers"][0],
                         "reason": rec.get("limitations",
                                             "pinned intent, offline closure unverified"),
                         "resolved_by": None,
                         "closure_state": rec.get("closure_state", "unknown"),
                         # A bulk upstream payload that was never downloaded is an
                         # *optional online signed* selection, never ISO content.
                         "declared_bytes": declared if isinstance(declared, int) else None,
                         "measured_bytes": measured if isinstance(measured, int) else None,
                         "requires_network": True}
                verification_required.append(entry)
                if entry["declared_bytes"] is not None:
                    optional_online.append(entry)
                self._accumulate_size(app, aid, sizes)
            elif status == STATUS_REFERENCE_ONLY:
                reference_only.append({"id": aid, "owner": app.get("owner", "separate existing owner")})
            elif status == STATUS_DOWNLOAD_ONLY:
                download_only.append({"id": aid, "requires_internet": True})
            else:
                refusals.append(f"{aid}: unrecognized install_status {status!r}")

        return {
            "kind": kind,
            "id": ident,
            "label": label,
            "read_only": True,
            "consent_required": True,
            "host_architecture": self.host_architecture,
            "applications": applications,
            "dependencies": dependencies,
            "debian": {
                "offline_packages": sorted(set(offline_packages)),
                "tokens_by_pack": {pack: sorted(tokens) for pack, tokens in sorted(offline_tokens.items())},
                "build_prerequisite": build_prerequisite,
            },
            "managed": {
                "packages": sorted(set(managed_packages)),
                "tokens_by_pack": {pack: sorted(tokens) for pack, tokens in sorted(managed_tokens.items())},
                "records": managed_records,
            },
            "sources": {
                "verification_required": verification_required,
                # Still an explicit refusal: no genuine installed support descriptor yet.
                "source_required": [entry["id"] for entry in verification_required],
                "optional_online_signed": optional_online,
                "reference_only": reference_only,
                "download_only": download_only,
            },
            "sizes": sizes,
            "editor": {"group": (editor_group or {}).get("group") if isinstance(editor_group, dict) else None,
                       "selected": editor_selected,
                       "declared": sorted(declared_editors),
                       "alternatives": list((editor_group or {}).get("options", [])) if isinstance(editor_group, dict) else []},
            "refusals": refusals,
            "excluded_from_default": sorted(exclusions),
        }

    @staticmethod
    def _accumulate_size(app: dict[str, Any], aid: str, sizes: dict[str, Any]) -> None:
        state = app.get("closure_state", "unknown")
        if state == "measured":
            sizes["measured_bytes"] += int(app.get("closure_bytes") or 0)
            sizes["measured"].append(aid)
        elif state == "declared":
            sizes["declared_bytes"] += int(app.get("closure_bytes") or 0)
            sizes["declared"].append(aid)
        else:
            sizes["unknown_count"] += 1
            sizes["unknown"].append(aid)


def resolve_selection(catalog: dict[str, Any], lock: dict[str, Any], kind: str, ident: str,
                      *, frozen_versions: dict[tuple[str, str], str] | None = None,
                      host_architecture: str | None = None,
                      extensions: dict[str, dict[str, Any]] | None = None,
                      selections: dict[str, Any] | None = None) -> dict[str, Any]:
    """Convenience wrapper building a Resolver and resolving one composition read-only."""
    resolver = Resolver(catalog, lock, frozen_versions, host_architecture=host_architecture,
                       extensions=extensions)
    return resolver.resolve(kind, ident, selections=selections)


def validate_catalog_and_lock(catalog: dict[str, Any], lock: dict[str, Any]) -> dict[str, Any]:
    """Full cross-validation of schema, identity, references, cycles and trust.

    Returns the validated vNext section. Raises AppPackSourcesError on any
    violation; never mutates the catalog and never touches the network.
    """
    vnext = _validate_vnext(catalog)
    load_sources_lock_records(lock)
    resolver = Resolver(catalog, lock, {})
    # Every application referenced must have a source record for at least one tier
    # OR be a pure offline-debian link already covered by the frozen closure.
    for aid, app in resolver.applications.items():
        if app.get("install_status") == STATUS_OFFLINE_DEBIAN:
            continue
        if app.get("install_status") == STATUS_BUILD_PREREQUISITE:
            continue
        if resolver.source_record(aid) is None:
            raise AppPackSourcesError(f"application {aid} has no matching source lock record")
    return vnext


def load_sources_lock_records(lock: dict[str, Any]) -> dict[str, Any]:
    """Validate an already-loaded lock dict against the source-record schema."""
    if not isinstance(lock, dict) or lock.get("schema_version") != LOCK_SCHEMA_VERSION:
        raise AppPackSourcesError("unsupported app sources lock schema")
    records = lock.get("records")
    if not isinstance(records, list) or not records:
        raise AppPackSourcesError("app sources lock must contain records")
    seen: set[tuple[str, str]] = set()
    for record in records:
        _validate_source_record(record, seen)
    return lock


# ---------------------------------------------------------------------------
# Additive managed-debian extension manifest: the only route by which a row that is
# NOT in the frozen 213-entry closure can become an exact, installable selection.
#
# The catalog and the source lock stay exactly as their author shipped them. This
# layer reads them and refuses anything that does not match, so an untrusted or
# merely *claimed* extension can never enlarge an allowlist: every record must agree
# with the canonical application identity, the pinned upstream version, the recorded
# architecture, the measured source digest and the signed repository index.
# ---------------------------------------------------------------------------

# Only these two catalog statuses may ever be converted by a managed-debian extension:
# a build prerequisite the 47-row signed closure supplies, or a non-Debian row whose
# upstream closure the source lock actually measured. Every other status is distinct.
EXTENSION_STATUSES = (STATUS_BUILD_PREREQUISITE, STATUS_VERIFICATION_REQUIRED)

EXTENSION_REQUIRED_FIELDS = (
    "app_id", "package", "version", "architecture", "pack", "filename", "relative_path",
    "sha256", "bytes", "install_kind", "source_kind", "upstream_version", "source_sha256",
    "source_bytes", "source_url", "license", "depends", "tree_sha256",
    "expected_executable", "installed_size_kb")
EXTENSION_INSTALL_KINDS = ("as-is-deb", "repackaged")
EXTENSION_SOURCE_KINDS = ("deb-upstream", "tar-gz-static-cli", "appimage-passthrough",
                         "zip-bundle", "python-wheel", "python-plan")
EXTENSION_REPOSITORY_FIELDS = ("repository_uri", "release_date_utc", "indices", "release",
                               "pins", "sources_stanza", "keyring_path")
# The same honesty guards the source lock already applies to provenance.
_EXTENSION_FORBIDDEN_MARKERS = ("trusted=yes", "allowinsecurerepositories",
                                "allowunauthenticated", "allowweakrepositories",
                                "verify=false", "check-valid-until=no")
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


def load_extension_manifest(path: str | Path | None = None) -> dict[str, Any]:
    """Read the installed extension manifest (no network, no effects, no defaults)."""
    selected = default_asset_path((EXTENSION_MANIFEST_PATH,), INSTALLED_EXTENSIONS_PATH) if path is None else path
    data = _read_json(selected, "app pack extension manifest")
    if data.get("schema") != EXTENSION_MANIFEST_SCHEMA:
        raise AppPackSourcesError("unsupported app-pack extension manifest schema")
    return data


def _require_text(node: dict[str, Any], name: str, label: str, *,
                  pattern: re.Pattern | None = None) -> str:
    value = node.get(name)
    if not isinstance(value, str) or not value:
        raise AppPackSourcesError(f"{label}: {name} must be recorded")
    if pattern is not None and not pattern.fullmatch(value):
        raise AppPackSourcesError(f"{label}: {name} is not a valid value")
    return value


def _require_int(node: dict[str, Any], name: str, label: str) -> int:
    value = node.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise AppPackSourcesError(f"{label}: {name} must be a non-negative integer")
    return value


def _validate_python_plan_extension(row: dict[str, Any], label: str) -> None:
    """Join the multi-input plan and measured payload; this conveys no publisher trust.

    The archive builder already validates/consumes artifact bytes. At this read-only
    resolver boundary those facts are tied to the archive/index pin, not re-created
    by a claimed verification flag or by re-opening build-host paths.
    """
    def refuse(message):
        raise AppPackSourcesError(f'{label}: Python plan {message}')

    if not isinstance(row.get('license'), dict):
        refuse('license evidence must be an object')

    def closed(node, required, optional=()):
        if not isinstance(node, dict) or not set(required) <= set(node) or set(node) - set(required) - set(optional):
            refuse('has an incomplete or unknown schema field')

    def relative(value):
        if not isinstance(value, str) or not value or value.startswith('/') or '\\' in value or '\x00' in value or any(
                p in ('', '.', '..') for p in value.split('/')):
            refuse('contains a noncanonical relative path')
        return value

    def pin(node, path_key):
        path = relative(node.get(path_key))
        sha = node.get('sha256')
        size = node.get('bytes')
        if not isinstance(sha, str) or not _SHA256_HEX.fullmatch(sha) or isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            refuse('has an invalid input identity')
        return {'path': path, 'sha256': sha, 'bytes': size}

    plan = row.get('python_plan')
    closed(plan, ('schema', 'app_id', 'package', 'target', 'layout', 'runtime', 'wheels',
                  'system_dependencies', 'entrypoint', 'notices', 'limits'),
           ('external_debian_python_distributions',))
    if plan['schema'] != 'herizon/python-payload-plan/v1':
        refuse('schema is unsupported')
    canonical = json.dumps(plan, sort_keys=True, separators=(',', ':')).encode('utf-8')
    sha = hashlib.sha256(canonical).hexdigest()
    if len(canonical) > 8 * 1024 * 1024 or (row.get('python_plan_sha256'), row['source_sha256'], row['source_bytes'], row['source_url']) != (
            sha, sha, len(canonical), 'herizon:python-plan:sha256:' + sha):
        refuse('source bytes and canonical plan identity differ')
    closed(plan['package'], ('name', 'version', 'architecture'))
    if plan['app_id'] != row['app_id'] or plan['package'] != {
            'name': row['package'], 'version': row['version'], 'architecture': row['architecture']} or row['upstream_version'] != row['version']:
        refuse('package identity differs')
    if row.get('install_kind') != 'repackaged' or row.get('source_authentication') != 'UNKNOWN':
        refuse('cannot assert publisher authentication or another install kind')
    closed(plan['layout'], ('declare',))
    if plan['layout']['declare'] not in ('private-tool', 'system-library'):
        refuse('layout is unsupported')
    target = plan['target']
    closed(target, ('python_full_version', 'implementation', 'abi', 'os', 'machine',
                    'architecture', 'libc', 'glibc_version', 'platform_release', 'platform_version'))
    if (target['os'], target['machine'], target['architecture'], target['libc']) != ('linux', 'x86_64', 'amd64', 'glibc'):
        refuse('target is unsupported')
    runtime = plan['runtime']
    if not isinstance(runtime, dict):
        refuse('runtime is missing')
    if runtime.get('kind') == 'system-python':
        closed(runtime, ('kind', 'python_full_version', 'abi', 'interpreter_package', 'interpreter_package_version'))
    elif runtime.get('kind') == 'private-runtime-archive':
        closed(runtime, ('kind', 'artifact_path', 'sha256', 'bytes', 'python_full_version',
                         'abi', 'archive_prefix', 'interpreter_member', 'license_member',
                         'counts', 'glibc_symbol_floor', 'provides_shared_libraries', 'notices'))
        if plan['layout']['declare'] != 'private-tool':
            refuse('private interpreter cannot provide a system library')
    else:
        refuse('runtime kind is unsupported')
    if (runtime['python_full_version'], runtime['abi']) != (target['python_full_version'], target['abi']):
        refuse('runtime and target differ')
    deps = plan['system_dependencies']
    if not isinstance(deps, list):
        refuse('dependencies are missing')
    names, pins = [], []
    for dep in deps:
        closed(dep, ('package', 'version', 'architecture', 'sha256', 'bytes', 'artifact_path', 'provides_shared_libraries'))
        if not isinstance(dep['package'], str) or not _PACKAGE.fullmatch(dep['package']) or not isinstance(dep['version'], str) or not re.fullmatch(r'[0-9][A-Za-z0-9.+:~\-]*', dep['version']):
            refuse('dependency name/version is invalid')
        if dep['architecture'] not in ('all', row['architecture']) or dep['package'] == row['package']:
            refuse('dependency architecture or self-provider differs')
        names.append(dep['package'])
        pins.append(f"{dep['package']} (= {dep['version']})")
    if len(set(names)) != len(names) or row['depends'] != sorted(names) or row.get('dependency_pins') != sorted(pins):
        refuse('dependency names and exact versions differ')
    if runtime['kind'] == 'system-python' and not any(
            d['package'] == runtime['interpreter_package'] and d['version'] == runtime['interpreter_package_version'] for d in deps):
        refuse('system interpreter has no exact Debian provider')
    closed(plan['wheels'], ('root_requirements', 'members'))
    if not isinstance(plan['wheels']['members'], list) or not plan['wheels']['members'] or not plan['wheels']['root_requirements']:
        refuse('wheel closure is missing')
    for wheel in plan['wheels']['members']:
        closed(wheel, ('artifact_path', 'sha256', 'bytes', 'notice'))
    for root in plan['wheels']['root_requirements']:
        closed(root, ('name', 'version', 'extras'))
    closed(plan['notices'], ('main',))
    main = plan['notices']['main']
    closed(main, ('path', 'sha256', 'bytes'), ('member', 'metadata_field'))
    main_pin = pin(main, 'path')
    if main.get('metadata_field'):
        refuse('main notice must carry actual text')
    input_map = {}
    def collect(node):
        if isinstance(node, dict):
            if 'sha256' in node and 'bytes' in node and ('artifact_path' in node or node.get('path')):
                item = pin(node, 'artifact_path' if 'artifact_path' in node else 'path')
                if item['path'] in input_map and input_map[item['path']] != item:
                    refuse('has conflicting input identities')
                input_map[item['path']] = item
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)
    collect(plan)
    expected_inputs = [input_map[p] for p in sorted(input_map)]
    if row.get('input_pins') != expected_inputs:
        refuse('input pins differ from the canonical source')
    measured = row.get('python_payload')
    if not isinstance(measured, dict):
        refuse('measured payload manifest is missing')
    body = json.dumps(measured, sort_keys=True, indent=1).encode('utf-8') + b'\n'
    if (hashlib.sha256(body).hexdigest(), len(body)) != (row.get('payload_manifest_sha256'), row.get('payload_manifest_bytes')):
        refuse('measured payload manifest identity differs')
    if (measured.get('schema'), measured.get('app_id'), measured.get('package'), measured.get('plan_sha256'), measured.get('tree_sha256'), measured.get('inputs'), measured.get('depends')) != (
            'herizon/python-payload/v1', row['app_id'], plan['package'], sha, row['tree_sha256'], expected_inputs, row['dependency_pins']):
        refuse('measured payload does not join the plan')
    interpreter = measured.get('interpreter', {})
    if any(interpreter.get(k) != runtime[k] for k in ('kind', 'python_full_version', 'abi')):
        refuse('measured interpreter differs')
    if runtime['kind'] == 'private-runtime-archive' and any(interpreter.get(k) != runtime[v] for k, v in (
            ('artifact', 'artifact_path'), ('artifact_sha256', 'sha256'), ('artifact_bytes', 'bytes'))):
        refuse('measured private runtime differs')
    if measured.get('runtime_staged') is not (runtime['kind'] == 'private-runtime-archive'):
        refuse('runtime staging differs')
    members = row.get('members')
    if not isinstance(members, list) or not all(isinstance(m, dict) for m in members):
        refuse('measured members are missing')
    paths = [relative(m.get('path')) for m in members]
    if len(paths) != len(set(paths)):
        refuse('measured members are ambiguous')
    by_path = dict(zip(paths, members))
    manifest_path = f"var/lib/herizon/app-packs/python-payloads/{row['app_id']}.json"
    manifest = by_path.get(manifest_path, {})
    if (row.get('payload_manifest_path'), measured.get('manifest_path'), manifest.get('sha256'), manifest.get('size')) != (
            manifest_path, manifest_path, row['payload_manifest_sha256'], row['payload_manifest_bytes']):
        refuse('payload manifest is not a measured package member')
    # The record cannot substitute/omit a wheel or launcher while retaining the
    # original manifest pin. R22 records integer modes; the payload manifest uses
    # the same modes serialized as octal strings.
    file_fields = ('path', 'kind', 'mode', 'size', 'sha256', 'target')
    expected_members = {}
    for member in measured.get('files', []):
        if not isinstance(member, dict):
            refuse('measured payload file is malformed')
        record = {key: member.get(key) for key in file_fields}
        try:
            record['mode'] = int(record['mode'], 8)
        except (TypeError, ValueError):
            refuse('measured payload file mode is malformed')
        path = relative(record['path'])
        if path in expected_members:
            refuse('measured payload file is duplicated')
        expected_members[path] = record
    expected_members[manifest_path] = {
        'path': manifest_path, 'kind': 'regular', 'mode': 0o644,
        'size': row['payload_manifest_bytes'], 'sha256': row['payload_manifest_sha256'], 'target': None}
    if by_path != expected_members:
        refuse('package member table differs from the measured payload manifest')
    entrypoint = plan['entrypoint']
    if not isinstance(entrypoint, dict):
        refuse('entrypoint is missing')
    if entrypoint.get('mode') == 'console-script':
        scripts = entrypoint.get('scripts')
        if not isinstance(scripts, list) or not scripts:
            refuse('console entrypoint has no scripts')
        # R20 preserves the declared script order and always publishes their
        # on-PATH link under usr/local/bin. This is a source-to-member identity,
        # not permission to select any existing regular file as an executable.
        names = [script.get('name', '') for script in scripts if isinstance(script, dict)]
        if len(names) != len(scripts) or not names[0]:
            refuse('console script identities are malformed')
        expected_entry = 'usr/local/bin/' + names[0]
        launcher_links = [item.get('on_path_link') or item.get('path')
                          for item in measured.get('launchers', []) if isinstance(item, dict)]
        if expected_entry not in launcher_links:
            refuse('console entrypoint differs from the measured launcher')
    elif entrypoint.get('mode') == 'library':
        import_name = entrypoint.get('import_name')
        if not isinstance(import_name, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*', import_name):
            refuse('library import identity is invalid')
        site_packages = measured.get('layout', {}).get('site_packages', '')
        prefix = site_packages.strip('/') + '/' + import_name.replace('.', '/')
        candidates = sorted(path for path, member in by_path.items() if member['kind'] == 'regular' and
                            (path.startswith(prefix + '/') or path == prefix + '.py'))
        if not candidates:
            refuse('library entrypoint is absent from the measured payload')
        expected_entry = candidates[0]
    else:
        refuse('entrypoint mode is unsupported')
    if row['expected_executable'] != expected_entry or expected_entry not in by_path:
        refuse('entrypoint differs from the canonical measured identity')
    license_node = row['license']
    if (license_node.get('member'), license_node.get('sha256'), license_node.get('bytes')) != (
            main_pin['path'], main_pin['sha256'], main_pin['bytes']):
        refuse('main notice differs from source')
    notice = by_path.get(license_node.get('payload_path'), {})
    if (notice.get('sha256'), notice.get('size')) != (main_pin['sha256'], main_pin['bytes']):
        refuse('main notice differs from measured package bytes')
    if not any(n.get('path') == main_pin['path'] and n.get('sha256') == main_pin['sha256'] and n.get('payload_path') == license_node['payload_path'] for n in measured.get('notices', [])):
        refuse('main notice is absent from measured manifest')


_INSTALLED_TARGET_UNSET = object()


def validate_extension_manifest(manifest: dict[str, Any], catalog: dict[str, Any],
                                lock: dict[str, Any], *,
                                host_architecture: str | None = None,
                                dependency_allowlist: set[str] | None = None,
                                target_root: Any = _INSTALLED_TARGET_UNSET
                                ) -> dict[str, Any]:
    """Cross-check every extension record against the catalog, the lock and the index.

    Returns ``{"by_app", "by_package", "records", "repository", "suite"}`` ready to
    hand to :class:`Resolver` as ``extensions=by_app``. Raises on the first mismatch:
    there is no partial acceptance, and no record is trusted because a field says it
    was verified.
    """
    if not isinstance(manifest, dict) or manifest.get("schema") != EXTENSION_MANIFEST_SCHEMA:
        raise AppPackSourcesError("unsupported app-pack extension manifest schema")
    vnext = _validate_vnext(catalog)
    load_sources_lock_records(lock)
    applications = {app["id"]: app for app in vnext["applications"]}
    frozen_names = catalog_debian_names(catalog)
    packs = catalog.get("packs")
    if not isinstance(packs, dict):
        raise AppPackSourcesError("catalog packs are required")
    lock_records = {(rec["tier"], rec["id"]): rec for rec in lock["records"]}

    suite = _require_text(manifest, "suite", "extension manifest")
    document_arch = _require_text(manifest, "architecture", "extension manifest",
                                 pattern=_ARCHITECTURE)
    repository = manifest.get("repository")
    if not isinstance(repository, dict):
        raise AppPackSourcesError("extension manifest must carry its repository block")
    for field in EXTENSION_REPOSITORY_FIELDS:
        if field not in repository:
            raise AppPackSourcesError(f"extension repository is missing {field}")
    _require_text(repository, "repository_uri", "extension repository")
    _require_text(repository, "release_date_utc", "extension repository")
    _require_text(repository, "keyring_path", "extension repository")
    blob = json.dumps(repository, ensure_ascii=False).lower()
    for marker in _EXTENSION_FORBIDDEN_MARKERS:
        if marker in blob:
            raise AppPackSourcesError(
                f"extension repository carries an authentication-weakening option: {marker}")

    records = manifest.get("packages")
    if not isinstance(records, list) or not records:
        raise AppPackSourcesError("extension manifest must carry packages")
    seen_packages: dict[str, str] = {}
    seen_apps: dict[str, str] = {}
    by_app: dict[str, dict[str, Any]] = {}
    by_package: dict[str, dict[str, Any]] = {}
    known_names = set(frozen_names) | ({str(name) for name in (dependency_allowlist or set())})
    for raw in records:
        if not isinstance(raw, dict):
            raise AppPackSourcesError("extension record must be an object")
        label = f"extension record {raw.get('package')!r}"
        for field in EXTENSION_REQUIRED_FIELDS:
            if field not in raw:
                raise AppPackSourcesError(f"{label}: missing {field}")
        aid = _require_text(raw, "app_id", label, pattern=_ID)
        package = _require_text(raw, "package", label, pattern=_PACKAGE)
        version = _require_text(raw, "version", label)
        architecture = _require_text(raw, "architecture", label, pattern=_ARCHITECTURE)
        pack = _require_text(raw, "pack", label)
        filename = _require_text(raw, "filename", label)
        relative = _require_text(raw, "relative_path", label)
        sha256 = _require_text(raw, "sha256", label, pattern=_SHA256_HEX)
        source_sha = _require_text(raw, "source_sha256", label, pattern=_SHA256_HEX)
        tree_sha = _require_text(raw, "tree_sha256", label, pattern=_SHA256_HEX)
        _require_int(raw, "bytes", label)
        _require_int(raw, "source_bytes", label)
        _require_int(raw, "installed_size_kb", label)
        if raw["install_kind"] not in EXTENSION_INSTALL_KINDS:
            raise AppPackSourcesError(f"{label}: unknown install_kind {raw['install_kind']!r}")
        if raw["source_kind"] not in EXTENSION_SOURCE_KINDS:
            raise AppPackSourcesError(f"{label}: unknown source_kind {raw['source_kind']!r}")
        if raw['source_kind'] == 'python-plan':
            try:
                _validate_python_plan_extension(raw, label)
            except (KeyError, TypeError, ValueError) as exc:
                if isinstance(exc, AppPackSourcesError):
                    raise
                raise AppPackSourcesError(f'{label}: malformed Python-plan evidence') from exc
        elif any(name in raw for name in ('python_plan', 'python_plan_sha256',
                                         'python_payload', 'dependency_pins')):
            raise AppPackSourcesError(f'{label}: Python-plan evidence requires its own source kind')
        license_node = raw["license"]
        if not isinstance(license_node, dict):
            raise AppPackSourcesError(f"{label}: license evidence must be recorded")
        spdx = _require_text(license_node, "spdx", f"{label} license")
        if "unknown" in spdx.lower():
            raise AppPackSourcesError(f"{label}: the license is not identified")
        _require_text(license_node, "source_url", f"{label} license")
        _require_text(license_node, "member", f"{label} license")
        _require_text(license_node, "sha256", f"{label} license", pattern=_SHA256_HEX)
        depends = raw["depends"]
        if not isinstance(depends, list) or not all(isinstance(d, str) and _PACKAGE.fullmatch(d)
                                                    for d in depends):
            raise AppPackSourcesError(f"{label}: depends must be Debian package names")
        expected = f"{package}_{version.replace(':', '%3a')}_{architecture}.deb"
        if filename != expected or relative != f"{pack}/{filename}":
            raise AppPackSourcesError(f"{label}: filename does not match its identity "
                                     f"(expected {pack}/{expected})")
        if package in seen_packages:
            raise AppPackSourcesError(f"{label}: duplicate package for {seen_packages[package]}")
        if aid in seen_apps:
            raise AppPackSourcesError(f"{label}: duplicate record for application {aid}")
        seen_packages[package] = aid
        seen_apps[aid] = package
        if pack not in packs or pack == "core":
            raise AppPackSourcesError(f"{label}: pack {pack!r} is not a published optional pack")
        if package in frozen_names:
            raise AppPackSourcesError(
                f"{label}: {package} is a frozen catalog entry; extensions are additive only")
        if architecture not in (document_arch, "all"):
            raise AppPackSourcesError(f"{label}: arch {architecture} outside {document_arch}")
        if host_architecture is not None and architecture not in (host_architecture, "all"):
            raise AppPackSourcesError(
                f"{label}: arch {architecture} != host {host_architecture}")

        app = applications.get(aid)
        if app is None:
            raise AppPackSourcesError(
                f"{label}: {aid} is not a canonical application identity in this catalog")
        status = app.get("install_status")
        if status == STATUS_REFERENCE_ONLY or status == STATUS_DOWNLOAD_ONLY:
            raise AppPackSourcesError(
                f"{label}: {aid} stays {status}; its own owner and route are preserved")
        if status == STATUS_OFFLINE_DEBIAN:
            raise AppPackSourcesError(
                f"{label}: {aid} is already in the frozen offline closure")
        if status not in EXTENSION_STATUSES:
            raise AppPackSourcesError(f"{label}: {aid} status {status!r} is not extensible")
        if status == STATUS_BUILD_PREREQUISITE:
            if app.get("debian_package") != package:
                raise AppPackSourcesError(
                    f"{label}: the catalog links {aid} to {app.get('debian_package')!r}, "
                    f"not {package!r}")
        else:  # verification-required
            tier = (app.get("tiers") or [""])[0]
            if tier == "flatpak":
                raise AppPackSourcesError(
                    f"{label}: {aid} is a flatpak row; no genuine installed flatpak support "
                    "descriptor exists, so it stays an explicit refusal")
            record = lock_records.get((tier, aid))
            if record is None:
                raise AppPackSourcesError(f"{label}: no source lock record for {tier}/{aid}")
            if record.get("install_status") != STATUS_VERIFICATION_REQUIRED:
                raise AppPackSourcesError(f"{label}: lock status drifted for {aid}")
            if record.get("closure_state") != "measured":
                raise AppPackSourcesError(
                    f"{label}: {aid} has no measured upstream closure; a boolean claim of "
                    "verification is never an enablement")
            if record.get("sha256") != source_sha:
                raise AppPackSourcesError(
                    f"{label}: source digest differs from the pinned lock digest")
            if record.get("version") != raw["upstream_version"]:
                raise AppPackSourcesError(
                    f"{label}: upstream version {raw['upstream_version']!r} != lock "
                    f"{record.get('version')!r}")
            lock_arch = record.get("architecture")
            if lock_arch not in (None, "all", architecture):
                raise AppPackSourcesError(
                    f"{label}: lock arch {lock_arch!r} conflicts with {architecture}")
        by_app[aid] = raw
        by_package[package] = raw

    # Installed status is an internal Python-only supplement. It never enlarges
    # a non-Python closure or changes the existing explicit legacy allowlist API.
    installed_python = set()
    if target_root is not _INSTALLED_TARGET_UNSET:
        from li.app_pack_dependency_providers import installed_python_dependency_providers
        installed_python = installed_python_dependency_providers(manifest, target_root=target_root)
    # The dependency closure must be provably satisfiable from this image alone.
    for aid, raw in sorted(by_app.items()):
        permitted = known_names | (installed_python if raw["source_kind"] == "python-plan" else set())
        unresolved = [name for name in raw["depends"]
                      if name not in permitted and name not in by_package]
        if unresolved:
            raise AppPackSourcesError(
                f"extension record {raw['package']!r}: no proven Debian provider for "
                + ", ".join(sorted(unresolved)))

    _match_repository_pins(repository, by_package)
    return {"by_app": by_app, "by_package": by_package, "records": records,
            "repository": repository, "suite": suite, "architecture": document_arch}


def _match_repository_pins(repository: dict[str, Any],
                          by_package: dict[str, dict[str, Any]]) -> None:
    """Every index pin must name exactly one validated record, and vice versa."""
    pins = repository.get("pins")
    if not isinstance(pins, list) or not pins:
        raise AppPackSourcesError("extension repository carries no package pins")
    pinned: dict[str, dict[str, Any]] = {}
    for pin in pins:
        if not isinstance(pin, dict):
            raise AppPackSourcesError("extension repository pin must be an object")
        name = _require_text(pin, "package", "extension repository pin")
        if name in pinned:
            raise AppPackSourcesError(f"extension repository pin {name} is duplicated")
        pinned[name] = pin
    if set(pinned) != set(by_package):
        missing = sorted(set(by_package) - set(pinned))
        extra = sorted(set(pinned) - set(by_package))
        raise AppPackSourcesError(
            "extension repository pins differ from the validated records"
            + (f"; unpinned: {', '.join(missing)}" if missing else "")
            + (f"; unknown pin: {', '.join(extra)}" if extra else ""))
    for name, pin in sorted(pinned.items()):
        record = by_package[name]
        for field in ("version", "architecture", "pack", "filename", "relative_path",
                       "sha256", "bytes"):
            if pin.get(field) != record[field]:
                raise AppPackSourcesError(
                    f"extension repository pin {name}.{field} differs from the record")
        if list(pin.get("depends", [])) != list(record["depends"]):
            raise AppPackSourcesError(
                f"extension repository pin {name}.depends differs from the record")


def extension_manifest_identities(manifest: dict[str, Any], catalog: dict[str, Any],
                                  lock: dict[str, Any], *,
                                  host_architecture: str | None = None,
                                  dependency_allowlist: set[str] | None = None
                                  ) -> dict[str, dict[str, Any]]:
    """The exact ``app_id -> managed record`` table a :class:`Resolver` may accept."""
    return validate_extension_manifest(manifest, catalog, lock,
                                        host_architecture=host_architecture,
                                        dependency_allowlist=dependency_allowlist)["by_app"]


def source_required_reason(aid: str, app: dict[str, Any],
                          lock_record: dict[str, Any] | None) -> str:
    """Why a row is still source-required, in the row's own measured terms."""
    if lock_record is None:
        return "no source lock record exists for this identity"
    if lock_record.get("closure_state") != "measured":
        return "the upstream closure is unmeasured, so no installable Debian package exists yet"
    if not lock_record.get("sha256"):
        return "the artifact digest is not locally measured, only declared"
    return f"{aid} still has no validated managed-debian descriptor"
