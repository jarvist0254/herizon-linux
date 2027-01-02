"""Root helper: selected APT transaction survives closure of its GUI caller.

The GUI installer hands this helper exactly one allowlisted pack name and may
then close, so the transaction runs detached and writes into a root-owned
regular file instead of a GUI-owned pipe.

A pack that carries the Cockpit package also carries a service decision, and at
this late entry point there is no GUI selection left to consult. That decision
therefore comes from the one authority that can prove it on an installed
system: the persisted install-role marker of the trusted installed root. The
marker must be a regular, root-owned, non-symlink file whose entire bounded
content is one exact role token as written by the role authority; a missing,
malformed, oversized, unreadable or wrongly-owned marker refuses the
transaction before APT is reached. ``HERIZON_INSTALL_ROLE`` is never read here,
there is no default role to fall back to, and a pack without Cockpit is
installed exactly as before, with no marker read at all.

When a role was required, the validated root and role are handed to the guarded
seam and the reported outcome is never discarded: only a service default the
seam recorded as applied or preserved counts as success. Anything else,
including no record at all, surfaces on the operation log and through a failing
exit code.

A composed (vNext) selection arrives through the same single entry point as one
extra argv shape, ``--composition kind ident``, and carries nothing but that
closed address: no package name, URL, path, command or catalog ever crosses the
UI-to-root boundary. Every authority-bearing input is derived here from fixed
installed paths — the shipped catalog, the source lock beside it, the frozen
artifact cache, the installed system's own native Debian architecture and the
same persisted role marker. The composition is planned and verified through the
existing catalog seam before any effect, and the persisted role is consulted
only when the composed closure actually carries the Cockpit package.
"""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Any

from li import app_pack_sources, desktop_service_policy
from li.app_packs import (install_composition, install_pack, load_catalog, load_extension_manifest,
                          load_extension_versions, load_frozen_versions,
                          load_sources_lock, packages_for_pack, plan_composition, validate_vnext, _validated_extensions)
from li.sidecar_mode import InstallRole, MARKER_RELATIVE_PATH, MARKER_SIZE_BOUND

# Fixed, non-negotiable surfaces: the catalog the image ships, the log
# directory the image creates, and the single installed root this helper
# installs into and reads its persisted role from.
CATALOG_PATH = '/opt/herizon/app-packs/catalog.json'
LOGS_PATH = Path('/var/log/herizon/app-packs')
LOG_TAIL_BOUND = 262_144
TRUSTED_TARGET_ROOT = '/'

# The same fixed discipline for a composed selection: the source lock beside the
# catalog, the frozen artifact cache the image stages, the one argv shape that
# selects composition mode, and the installed dpkg architecture file.
LOCK_PATH = '/opt/herizon/app-packs/app_sources.lock.json'
CACHE_PATH = '/var/cache/herizon/app-packs'
DPKG_ARCH_RELATIVE_PATH = 'var/lib/dpkg/arch-native'
COMPOSITION_FLAG = '--composition'
COMPOSITION_LOG_PREFIX = 'composition'

# The marker location is never redefined here: it is the role authority's own
# relative marker path, taken apart so no caller can smuggle a different one.
_MARKER_PARENT_PARTS = Path(MARKER_RELATIVE_PATH).parent.parts
_MARKER_NAME = Path(MARKER_RELATIVE_PATH).name
_MARKER_SIZE_BOUND = MARKER_SIZE_BOUND
_ROOT_UID = 0

# The architecture file is likewise taken apart from one fixed relative path so
# no caller can point the composition seam at a different one.
_ARCH_PARENT_PARTS = Path(DPKG_ARCH_RELATIVE_PATH).parent.parts
_ARCH_NAME = Path(DPKG_ARCH_RELATIVE_PATH).name

_DIRECTORY_OPEN_FLAGS = (
    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
)
_MARKER_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
# Without link-refusing opens the verification below would be a no-op, so the
# helper refuses the whole transaction instead of pretending to have checked.
_CAN_VERIFY_MARKER_PATHS = bool(getattr(os, "O_DIRECTORY", 0) and getattr(os, "O_NOFOLLOW", 0))

# Closed refusal vocabulary. No refusal text is ever built from marker bytes,
# file contents or a path supplied by an untrusted caller.
REFUSAL_ROOT_UNVERIFIED = 'persisted-role-root-is-not-a-verified-directory'
REFUSAL_DIRECTORY_UNVERIFIED = 'persisted-role-directory-is-not-a-verified-directory'
REFUSAL_MISSING = 'persisted-role-marker-is-missing'
REFUSAL_UNREADABLE = 'persisted-role-marker-cannot-be-read'
REFUSAL_SYMLINK = 'persisted-role-marker-is-a-symlink'
REFUSAL_NOT_REGULAR = 'persisted-role-marker-is-not-a-regular-file'
REFUSAL_NOT_ROOT_OWNED = 'persisted-role-marker-is-not-root-owned'
REFUSAL_OVERSIZED = 'persisted-role-marker-exceeds-the-review-bound'
REFUSAL_CHANGED = 'persisted-role-marker-changed-while-reading'
REFUSAL_MALFORMED = 'persisted-role-marker-is-not-an-exact-role-token'
REFUSAL_POLICY_UNREPORTED = 'the-guarded-seam-reported-no-usable-service-default'

# Composition refusals are closed for the same reason: a refusal that reaches an
# operation log is one fixed token, never caller text and never catalog content
# the caller chose.
REFUSAL_COMPOSITION_SHAPE = 'composition-selection-address-is-not-valid'
REFUSAL_COMPOSITION_UNKNOWN = 'composition-selection-is-not-in-the-installed-catalog'
REFUSAL_COMPOSITION_REFUSED = 'composed-offline-closure-is-not-installable'
REFUSAL_CONFIRMATION_REQUIRED = 'explicit-user-confirmation-is-missing'
REFUSAL_ARCH_UNPROVEN = 'host-architecture-cannot-be-proven-from-installed-dpkg'

# Nothing may be installed on an unprovable architecture, and no composed
# refusal is ever reported without saying that no effect was reached.
_PRE_EFFECT_NOTE = 'no package transaction was started'

# The closed composition address: one of three kinds and one catalog identifier.
# The identifier alphabet mirrors the catalog's own identifier rule, so a legal
# catalog id is always nameable here and nothing else ever is.
COMPOSITION_KINDS = ('essential', 'capability', 'profession')
_IDENT_CHARACTERS = frozenset('abcdefghijklmnopqrstuvwxyz0123456789-_+.')
_IDENT_LEADING = frozenset('abcdefghijklmnopqrstuvwxyz0123456789')
_LABEL_CHARACTERS = frozenset('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_+.')
_ARCH_CHARACTERS = frozenset('abcdefghijklmnopqrstuvwxyz0123456789-')
_IDENT_BOUND = 64
_LOG_LABEL_BOUND = 96
_ARCH_NAME_BOUND = 32
_ARCH_SIZE_BOUND = 256
_REFUSAL_DETAIL_BOUND = 320

# Only these two outcomes of a required service default are success. Anything
# else, including an absent record, fails the transaction loudly.
_ACCEPTED_DEFAULT_OUTCOMES = (desktop_service_policy.STATUS_APPLIED,
                              desktop_service_policy.STATUS_PRESERVED)
_POLICY_REASONS = frozenset(
    value for name, value in vars(desktop_service_policy).items()
    if name.startswith('REASON_') and isinstance(value, str)
)


class InstallRoleMarkerError(RuntimeError):
    """The persisted installation role is unusable, so nothing may be installed."""


class DesktopServiceDefaultError(RuntimeError):
    """A required fresh-Desktop service default could not be established."""


class CompositionSelectionError(ValueError):
    """The requested kind/identifier is not one address this catalog can offer."""


class CompositionRefusalError(RuntimeError):
    """The composed closure is not installable offline, so nothing was requested."""


def _root_text(target_root: Any) -> str | None:
    """Accepted root text: str or path-like only, never bytes, never empty."""
    if isinstance(target_root, bytes) or not isinstance(target_root, (str, os.PathLike)):
        return None
    try:
        text = os.fspath(target_root)
    except (TypeError, ValueError):
        return None
    if not isinstance(text, str) or not text:
        return None
    return text


def _stat_uid(st: os.stat_result) -> int:
    return getattr(st, "st_uid", -1)


def _close_chain(fds: list[int]) -> None:
    for fd in reversed(fds):
        try:
            os.close(fd)
        except OSError:
            pass


def _refusal(reason: str) -> InstallRoleMarkerError:
    return InstallRoleMarkerError(reason)


def _parse_marker_body(body: bytes) -> InstallRole:
    """Accept only the exact whole content the role authority itself writes."""
    try:
        text = body.decode('utf-8')
    except UnicodeDecodeError:
        raise _refusal(REFUSAL_MALFORMED) from None
    token = text[:-1] if text.endswith('\n') else text
    role = InstallRole.try_parse(token)
    if role is None or role.marker_text() != text:
        raise _refusal(REFUSAL_MALFORMED)
    return role


def read_persisted_install_role(target_root: Any = None) -> InstallRole:
    """Read and strictly parse the marker persisted under ``target_root``.

    The chain is opened component by component with every link and non-directory
    refused, the entry itself is inspected without ever being followed, and only
    then is it read through its own descriptor, bounded, re-verified against the
    identity that passed inspection, and parsed by the closed role authority.
    Every failure raises ``InstallRoleMarkerError`` with one fixed reason: this
    helper never guesses a role and never defaults to one.
    """
    root_text = _root_text(TRUSTED_TARGET_ROOT if target_root is None else target_root)
    if not _CAN_VERIFY_MARKER_PATHS or root_text is None or not os.path.isabs(root_text):
        raise _refusal(REFUSAL_ROOT_UNVERIFIED)
    chain: list[int] = []
    try:
        try:
            chain.append(os.open(root_text, _DIRECTORY_OPEN_FLAGS))
        except OSError:
            raise _refusal(REFUSAL_ROOT_UNVERIFIED) from None
        for part in _MARKER_PARENT_PARTS:
            try:
                chain.append(os.open(part, _DIRECTORY_OPEN_FLAGS, dir_fd=chain[-1]))
            except OSError:
                raise _refusal(REFUSAL_DIRECTORY_UNVERIFIED) from None
        parent_fd = chain[-1]
        try:
            marker_stat = os.lstat(_MARKER_NAME, dir_fd=parent_fd)
        except FileNotFoundError:
            raise _refusal(REFUSAL_MISSING) from None
        except OSError:
            raise _refusal(REFUSAL_UNREADABLE) from None
        if stat.S_ISLNK(marker_stat.st_mode):
            raise _refusal(REFUSAL_SYMLINK)
        if not stat.S_ISREG(marker_stat.st_mode):
            raise _refusal(REFUSAL_NOT_REGULAR)
        if _stat_uid(marker_stat) != _ROOT_UID:
            raise _refusal(REFUSAL_NOT_ROOT_OWNED)
        if marker_stat.st_size > _MARKER_SIZE_BOUND:
            raise _refusal(REFUSAL_OVERSIZED)
        try:
            fd = os.open(_MARKER_NAME, _MARKER_OPEN_FLAGS, dir_fd=parent_fd)
        except OSError:
            raise _refusal(REFUSAL_UNREADABLE) from None
        try:
            opened = os.fstat(fd)
            if (opened.st_dev, opened.st_ino) != (marker_stat.st_dev, marker_stat.st_ino):
                raise _refusal(REFUSAL_CHANGED)
            if (not stat.S_ISREG(opened.st_mode) or _stat_uid(opened) != _ROOT_UID
                    or opened.st_size > _MARKER_SIZE_BOUND
                    or opened.st_size != marker_stat.st_size):
                raise _refusal(REFUSAL_CHANGED)
            try:
                body = os.read(fd, opened.st_size + 1)
            except OSError:
                raise _refusal(REFUSAL_UNREADABLE) from None
        except OSError:
            raise _refusal(REFUSAL_UNREADABLE) from None
        finally:
            os.close(fd)
        if len(body) != opened.st_size:
            raise _refusal(REFUSAL_CHANGED)
        return _parse_marker_body(body)
    finally:
        _close_chain(chain)


def selected_pack_role(pack: str, packages: list[str], *, target_root: Any = None) -> InstallRole | None:
    """The installed role a Cockpit-carrying pack must be judged against.

    A pack without the Cockpit package carries no service decision here, so its
    marker is never opened: the returned role is None and the caller keeps the
    pre-existing install contract exactly as it was.
    """
    if desktop_service_policy.COCKPIT_PACKAGE not in packages:
        return None
    return read_persisted_install_role(target_root)


def _parse_arch_body(body: bytes, size: int) -> str | None:
    """The single token written by the Debian 13 dpkg postinst."""
    if len(body) != size or not body:
        return None
    try:
        text = body.decode('utf-8')
    except UnicodeDecodeError:
        return None
    token = text.removesuffix('\n')
    if not token or token in ('all','any','native','source') or not token[0].isalnum():
        return None
    if not token or len(token) > _ARCH_NAME_BOUND or token != token.lower():
        return None
    if any(character not in _ARCH_CHARACTERS for character in token):
        return None
    return token


def read_installed_host_architecture(target_root: Any = None) -> str | None:
    """The installed system's own native Debian architecture, read fail-closed.

    The composition seam can only refuse a wrong-architecture artifact if it
    knows what architecture this machine actually is, so that value comes from
    the fixed ``var/lib/dpkg/arch-native`` inside the verified trusted root and through
    the same link-refusing, bounded, re-verified descriptor discipline as the
    role marker. It is never taken from a caller, never from the environment and
    never guessed: an absent, unreadable, symlinked, oversized or malformed file
    returns None and the caller must refuse.
    """
    root_text = _root_text(TRUSTED_TARGET_ROOT if target_root is None else target_root)
    if not _CAN_VERIFY_MARKER_PATHS or root_text is None or not os.path.isabs(root_text):
        return None
    chain: list[int] = []
    try:
        try:
            chain.append(os.open(root_text, _DIRECTORY_OPEN_FLAGS))
            for part in _ARCH_PARENT_PARTS:
                chain.append(os.open(part, _DIRECTORY_OPEN_FLAGS, dir_fd=chain[-1]))
                directory = os.fstat(chain[-1])
                if _stat_uid(directory) != _ROOT_UID or directory.st_mode & 0o022:
                    return None
        except OSError:
            return None
        parent_fd = chain[-1]
        try:
            found = os.lstat(_ARCH_NAME, dir_fd=parent_fd)
        except OSError:
            return None
        if (not stat.S_ISREG(found.st_mode) or _stat_uid(found) != _ROOT_UID
                or found.st_mode & 0o022 or found.st_size <= 0 or found.st_size > _ARCH_SIZE_BOUND):
            return None
        try:
            fd = os.open(_ARCH_NAME, _MARKER_OPEN_FLAGS | os.O_NONBLOCK, dir_fd=parent_fd)
        except OSError:
            return None
        try:
            opened = os.fstat(fd)
            if ((opened.st_dev, opened.st_ino) != (found.st_dev, found.st_ino)
                    or not stat.S_ISREG(opened.st_mode) or _stat_uid(opened) != _ROOT_UID
                    or opened.st_mode & 0o022 or opened.st_size != found.st_size or opened.st_size > _ARCH_SIZE_BOUND):
                return None
            try:
                body = os.read(fd, opened.st_size + 1)
            except OSError:
                return None
        finally:
            os.close(fd)
        return _parse_arch_body(body, opened.st_size)
    finally:
        _close_chain(chain)


def _reported_reason(status: Any) -> str:
    """One fixed policy reason, or the fixed unreported phrase, and nothing else."""
    reason = status.get('reason') if isinstance(status, dict) else None
    if isinstance(reason, str) and reason in _POLICY_REASONS:
        return reason
    return REFUSAL_POLICY_UNREPORTED


def install_selected_pack(pack: str, catalog: dict[str, Any], *, target_root: Any = None) -> None:
    """Run exactly one selected transaction under the installed system's own role.

    Raises ``InstallRoleMarkerError`` before any package is requested when a
    Cockpit-carrying pack has no usable persisted role, and
    ``DesktopServiceDefaultError`` when the guarded seam did not establish the
    service default it was asked to establish. A caller that reports these has
    never silently claimed success.
    """
    root = TRUSTED_TARGET_ROOT if target_root is None else target_root
    packages = packages_for_pack(pack, catalog)
    arguments: dict[str, Any] = {'catalog': catalog}
    status: dict[str, Any] = {}
    role = selected_pack_role(pack, packages, target_root=root)
    if role is not None:
        arguments['target_root'] = root
        arguments['role'] = role
        arguments['desktop_default_status'] = status
    install_pack(pack, **arguments)
    if role is None:
        return
    outcome = status.get('status') if isinstance(status, dict) else None
    if outcome not in _ACCEPTED_DEFAULT_OUTCOMES:
        raise DesktopServiceDefaultError(
            'the required fresh-Desktop service default could not be established'
            ': ' + _reported_reason(status))


def composition_shape(kind: Any, ident: Any) -> tuple[str, str]:
    """Gate the only two tokens a composition request carries, before any effect.

    The kind must be one of the three closed layer names and the identifier one
    bounded, path-safe catalog token. Nothing is read, planned, logged or
    requested from a selection this cannot name: a hostile or malformed address
    is refused here, which is also what keeps the operation log filename inside
    one fixed shape.
    """
    if type(kind) is not str or type(ident) is not str:
        raise CompositionSelectionError(REFUSAL_COMPOSITION_SHAPE + '; ' + _PRE_EFFECT_NOTE)
    if kind not in COMPOSITION_KINDS:
        raise CompositionSelectionError(REFUSAL_COMPOSITION_SHAPE + '; ' + _PRE_EFFECT_NOTE)
    if not ident or len(ident) > _IDENT_BOUND or ident != ident.strip():
        raise CompositionSelectionError(REFUSAL_COMPOSITION_SHAPE + '; ' + _PRE_EFFECT_NOTE)
    if ident[0] not in _IDENT_LEADING:
        raise CompositionSelectionError(REFUSAL_COMPOSITION_SHAPE + '; ' + _PRE_EFFECT_NOTE)
    if any(character not in _IDENT_CHARACTERS for character in ident):
        raise CompositionSelectionError(REFUSAL_COMPOSITION_SHAPE + '; ' + _PRE_EFFECT_NOTE)
    return kind, ident


def _label_token(value: str) -> str:
    """Defense in depth for the log filename: only path-safe characters survive."""
    return ''.join(character if character in _LABEL_CHARACTERS else '-' for character in value)


def composition_log_label(kind: Any, ident: Any) -> str:
    """The one bounded log filename a composition selection may produce."""
    shape_kind, shape_ident = composition_shape(kind, ident)
    label = COMPOSITION_LOG_PREFIX + '-' + _label_token(shape_kind) + '-' + _label_token(shape_ident)
    return label[:_LOG_LABEL_BOUND]


def composition_idents(kind: str, catalog: dict[str, Any], lock: dict[str, Any]) -> frozenset[str]:
    """The identifiers this installed catalog offers for one closed layer."""
    validated = validate_vnext(catalog=catalog, lock=lock)
    if kind == 'essential':
        return frozenset({'essential'}) if isinstance(validated.get('essential_desktop'), dict) else frozenset()
    key = 'capabilities' if kind == 'capability' else 'professions'
    return frozenset(item['id'] for item in validated.get(key, [])
                     if isinstance(item, dict) and isinstance(item.get('id'), str))


def installed_composition_inputs(*, catalog: dict[str, Any] | None = None,
                                 lock: dict[str, Any] | None = None,
                                 cache_root: Any = None,
                                 target_root: Any = None) -> dict[str, Any]:
    """Derive every authority-bearing input a composition request may use.

    Each value comes from one fixed installed path, in this order: the catalog
    the image ships, the source lock beside it, the frozen artifact cache, the
    pinned version table inside that cache, and the installed system's own
    native Debian architecture. Cross-validation of catalog and lock happens
    before anything is planned, and a system that cannot prove its architecture
    raises instead of guessing one. Nothing here reads the persisted role
    marker: planning is read-only, and the role is consulted only once a closure
    that actually carries Cockpit is about to be installed.

    The keyword arguments are the same in-process seams the frozen one-pack
    helper already exposes for offline tests; the argv surface accepts only
    ``--composition kind ident`` and can never supply one of them.
    """
    cat = load_catalog(CATALOG_PATH) if catalog is None else catalog
    lk = load_sources_lock(LOCK_PATH) if lock is None else lock
    validate_vnext(catalog=cat, lock=lk)
    cache = CACHE_PATH if cache_root is None else cache_root
    table = load_frozen_versions(cache, cat)
    root = TRUSTED_TARGET_ROOT if target_root is None else target_root
    architecture = read_installed_host_architecture(root)
    if architecture is None:
        raise ValueError(REFUSAL_ARCH_UNPROVEN + '; ' + _PRE_EFFECT_NOTE)
    extensions = load_extension_manifest(cache)
    extension_versions = {}
    if extensions is not None:
        # Raw installed JSON must be validated, including a JSON object that tries
        # to look like an in-process normalized table. No file may self-assert trust.
        validated = _validated_extensions(
            extensions, cat, lk, cache, architecture, target_root=root)
        extension_versions = load_extension_versions(cache, validated['by_package'])
        extensions = validated
    return {'catalog': cat, 'lock': lk, 'cache_root': cache, 'target_root': root,
            'versions': table, 'host_architecture': architecture,
            'extensions': extensions, 'extension_versions': extension_versions}


def plan_selected_composition(kind: Any, ident: Any,
                              *, inputs: dict[str, Any] | None = None) -> dict[str, Any]:
    """The read-only, offline plan for one validated composition address."""
    kind, ident = composition_shape(kind, ident)
    supplied = installed_composition_inputs() if inputs is None else inputs
    if ident not in composition_idents(kind, supplied['catalog'], supplied['lock']):
        raise CompositionSelectionError(REFUSAL_COMPOSITION_UNKNOWN + '; ' + _PRE_EFFECT_NOTE)
    return plan_composition(kind, ident, catalog=supplied['catalog'], lock=supplied['lock'],
                            cache_root=supplied['cache_root'], versions=supplied['versions'],
                            host_architecture=supplied['host_architecture'],
                            extensions=supplied['extensions'],
                            extension_versions=supplied['extension_versions'],
                            target_root=supplied['target_root'])


def selected_composition_role(plan: dict[str, Any], *, target_root: Any = None) -> InstallRole | None:
    """The same service decision a Cockpit-carrying pack carries, for a closure.

    A composed closure that does not actually install the Cockpit package never
    opens the role marker, exactly as a Cockpit-free pack does not.
    """
    packages = plan.get('installable_offline') or []
    if desktop_service_policy.COCKPIT_PACKAGE not in packages:
        return None
    return read_persisted_install_role(target_root)


def _refusal_detail(refusals: Any) -> str:
    """Bounded plan refusal detail; the plan's own text, never a caller's."""
    if not isinstance(refusals, (list, tuple)):
        return ''
    joined = '; '.join(str(item) for item in refusals if isinstance(item, (str, bytes, int)))
    return joined[:_REFUSAL_DETAIL_BOUND]


def install_selected_composition(kind: Any, ident: Any, *, user_confirmed: bool,
                                 catalog: dict[str, Any] | None = None,
                                 lock: dict[str, Any] | None = None,
                                 cache_root: Any = None, target_root: Any = None,
                                 runner: Any = None) -> dict[str, Any]:
    """Install one composed selection, verified before any effect.

    This is the privileged composition path the installer's vNext chooser ends
    up on. It accepts only a closed layer kind and one catalog identifier, and it
    refuses — before the guarded seam is reached at all — when the address is
    malformed or unknown, when the caller has not carried an explicit
    confirmation, when the installed system cannot prove its own architecture,
    or when the composed offline closure is incomplete, corrupt, mixed or
    otherwise not installable. The complete pinned closure is verified through
    the existing catalog seam, which also deduplicates artifacts, and the trusted
    installed inputs (never a caller's package list) are handed to
    ``li.app_packs.install_composition``.

    ``user_confirmed`` is checked as the exact value ``True``: only the installer
    UI's explicit Yes, having caused the normal privileged execution request, may
    set it, and the request that arrives as ``--composition kind ident`` is that
    request. The ``runner`` seam is the one the frozen pack tests already use to
    keep APT fake in offline tests; production never supplies it.

    Raises ``InstallRoleMarkerError`` when a Cockpit-carrying closure has no
    usable persisted role and ``DesktopServiceDefaultError`` when the guarded
    seam did not establish the service default it was asked to establish.
    """
    kind, ident = composition_shape(kind, ident)
    if user_confirmed is not True:
        raise CompositionRefusalError(REFUSAL_CONFIRMATION_REQUIRED + '; ' + _PRE_EFFECT_NOTE)
    inputs = installed_composition_inputs(catalog=catalog, lock=lock, cache_root=cache_root,
                                          target_root=target_root)
    plan = plan_selected_composition(kind, ident, inputs=inputs)
    if not plan['install_allowed']:
        detail = _refusal_detail(plan.get('refusals'))
        raise CompositionRefusalError(REFUSAL_COMPOSITION_REFUSED + '; ' + _PRE_EFFECT_NOTE
                                      + (': ' + detail if detail else ''))
    arguments: dict[str, Any] = {
        'catalog': inputs['catalog'],
        'lock': inputs['lock'],
        'cache_root': inputs['cache_root'],
        'versions': inputs['versions'],
        'host_architecture': inputs['host_architecture'],
        'extensions': inputs['extensions'],
        'extension_versions': inputs['extension_versions'],
        'target_root': inputs['target_root'],
        'user_confirmed': True,
    }
    if runner is not None:
        arguments['runner'] = runner
    status: dict[str, Any] = {}
    role = selected_composition_role(plan, target_root=inputs['target_root'])
    if role is not None:
        arguments['target_root'] = inputs['target_root']
        arguments['role'] = role
        arguments['desktop_default_status'] = status
    install_composition(kind, ident, **arguments)
    outcome: Any = None
    if role is not None:
        outcome = status.get('status') if isinstance(status, dict) else None
        if outcome not in _ACCEPTED_DEFAULT_OUTCOMES:
            raise DesktopServiceDefaultError(
                'the required fresh-Desktop service default could not be established'
                ': ' + _reported_reason(status))
    return {'kind': kind, 'ident': ident, 'label': composition_log_label(kind, ident),
            'contributing_packs': plan['contributing_packs'],
            'packages': plan['installable_offline'], 'dedup': plan.get('dedup'),
            'role': role, 'service_default': outcome}


def _open_transaction_log(pack: str) -> int:
    logs = LOGS_PATH
    logs.mkdir(parents=True, exist_ok=True, mode=0o755)
    # The image creates this root-owned directory. Child stdout/stderr use a
    # regular file rather than a GUI-owned pipe, so closing Qt cannot interrupt
    # an approved dpkg transaction through a broken output pipe.
    fd = os.open(logs/(pack+'.log'), os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    os.dup2(fd, 1)
    os.dup2(fd, 2)
    return fd


def _seal_transaction_log(fd: int) -> None:
    length = os.lseek(fd, 0, os.SEEK_END)
    if length > LOG_TAIL_BOUND:
        os.lseek(fd, -LOG_TAIL_BOUND, os.SEEK_END)
        tail = os.read(fd, LOG_TAIL_BOUND)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, b'[Earlier installer output truncated]\n'+tail)
        os.ftruncate(fd, LOG_TAIL_BOUND+len(b'[Earlier installer output truncated]\n'))
    os.close(fd)


def main():
    argv = sys.argv[1:]
    composition = len(argv) == 3 and argv[0] == COMPOSITION_FLAG
    if not composition and len(argv) != 1:
        raise SystemExit('Select one app pack')
    log_label = argv[0]
    kind = ''
    ident = ''
    catalog: dict[str, Any] = {}
    fd = None
    code = 0
    try:
        if composition:
            kind, ident = argv[1], argv[2]
            # The log filename is settled before anything is read, so a hostile
            # address cannot make this helper create a file anywhere else.
            log_label = composition_log_label(kind, ident)
        else:
            catalog = load_catalog(CATALOG_PATH)
            packages_for_pack(log_label, catalog)
        fd = _open_transaction_log(log_label)
        if composition:
            # Arriving here through sudo/pkexec is the effect of the installer's
            # explicit Yes; the helper adds no confirmation of its own.
            install_selected_composition(kind, ident, user_confirmed=True)
        else:
            install_selected_pack(log_label, catalog)
    except InstallRoleMarkerError as exc:
        # Nothing was requested from APT: without a usable persisted role this
        # helper has no authority to install a Cockpit-carrying pack at all.
        print('Installation role is unusable, no package transaction was started: '
              + str(exc), file=sys.stderr, flush=True)
        code = 1
    except DesktopServiceDefaultError as exc:
        print('Package transaction completed but a required service default failed: '
              + str(exc), file=sys.stderr, flush=True)
        code = 1
    except Exception as exc:
        print('Offline package installation failed: '+str(exc), file=sys.stderr, flush=True)
        code = 1
    finally:
        if fd is not None:
            _seal_transaction_log(fd)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
