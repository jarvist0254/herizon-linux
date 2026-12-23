"""Fresh-Desktop default for the Cockpit socket enablement entry.

Herizon Desktop keeps Cockpit installable, but a Desktop installation must not
start its management socket by default. A packaged enablement symlink can
already be present in the installed tree, so the default is expressed here as
the removal of that one directory entry -- never the package, never the unit.

Four rules bound everything this module can do:

* one entry: the literal
  ``etc/systemd/system/sockets.target.wants/cockpit.socket`` inside an
  already-verified selected target root. Never a pattern, a glob or a walk, and
  never a live host path: a root must be an absolute real directory and is
  required from every caller.
* one shape: that entry must itself be a symbolic link whose recorded text is
  exactly the packaged vendor unit. Anything else -- an ordinary file, a
  directory, a relative link, a local copy, an alias -- is somebody else's
  decision and is left untouched.
* one operation: unlink that entry through the verified parent directory
  descriptor. Nothing is resolved through, traversed, deleted recursively,
  stopped, hidden or uninstalled, and no service or package tool is consulted;
  a parent that turns out to be a link or a non-directory aborts the action.
* one report: every outcome -- applied, preserved or refused -- is returned as
  a flat, serialisable record so a caller can surface a refusal instead of
  guessing, and so ``preserved`` never looks like a success.

Callers add their own gate: ``apply_finalization_desktop_default`` is the
installer-finalization seam and checks the validated role only;
``apply_post_apt_desktop_default`` is the guarded application-package seam and
additionally requires that the exact package was absent from the selected
target's own installed-package database before the transaction ran, and that
the caller's service-policy transaction is still in force.
"""

from __future__ import annotations

import errno
import os
import re
import stat
from typing import Any


COCKPIT_PACKAGE = "cockpit"

# The single entry this policy knows about, split into fixed components so no
# caller can smuggle a different path, pattern or traversal through it.
COCKPIT_ENABLE_PARENT_PARTS = ("etc", "systemd", "system", "sockets.target.wants")
COCKPIT_ENABLE_ENTRY_NAME = "cockpit.socket"
COCKPIT_ENABLE_ENTRY_RELATIVE = "/".join(
    COCKPIT_ENABLE_PARENT_PARTS + (COCKPIT_ENABLE_ENTRY_NAME,)
)

# The packaged vendor unit text that alone marks a neutral, distribution-made
# enablement link. Both spellings are the same file under the merged-/usr
# layout; any other recorded text is an explicit human choice and is preserved.
COCKPIT_VENDOR_UNIT_TARGETS = (
    "/lib/systemd/system/cockpit.socket",
    "/usr/lib/systemd/system/cockpit.socket",
)

# The selected target's own installed-package database, read-only.
DPKG_STATUS_PARENT_PARTS = ("var", "lib", "dpkg")
DPKG_STATUS_NAME = "status"
DPKG_STATUS_RELATIVE = "/".join(DPKG_STATUS_PARENT_PARTS + (DPKG_STATUS_NAME,))
DPKG_STATUS_SIZE_BOUND = 32 * 1024 * 1024
_DPKG_READ_CHUNK = 65536

PACKAGE_INSTALLED = "installed"
PACKAGE_ABSENT = "absent"
PACKAGE_STATE_UNKNOWN = "unknown"

ROLE_DESKTOP = "desktop"
ROLE_OTHER = "other"
ROLE_INVALID = "invalid"

STATUS_APPLIED = "applied"
STATUS_PRESERVED = "preserved"
STATUS_NOT_APPLIED = "not-applied"

ENTRY_STATE_ABSENT = "absent"
ENTRY_STATE_NOT_A_SYMLINK = "not-a-symlink"
ENTRY_STATE_NON_STANDARD_LINK = "non-standard-link"
ENTRY_STATE_STANDARD_LINK = "standard-vendor-link"
ENTRY_STATE_REMOVED = "removed"
ENTRY_STATE_UNVERIFIED = "unverified"

REASON_NO_TARGET_ROOT_SELECTED = "no-target-root-selected"
REASON_TARGET_ROOT_UNAVAILABLE = "target-root-is-not-an-absolute-real-directory"
REASON_ROLE_UNAVAILABLE = "installation-role-cannot-be-validated"
REASON_ROLE_NOT_DESKTOP = "installation-role-is-not-desktop"
REASON_INSTALLED_PACKAGE_STATE_UNAVAILABLE = "installed-package-state-cannot-be-established"
REASON_COCKPIT_INSTALLED_BEFORE_APT = "package-was-already-installed-before-the-transaction"
REASON_SERVICE_POLICY_TRANSACTION_NOT_IN_FORCE = "service-policy-transaction-is-not-in-force"
REASON_ENTRY_ABSENT = "enablement-entry-absent"
REASON_ENTRY_NOT_A_SYMLINK = "enablement-entry-is-not-a-symbolic-link"
REASON_LINK_TARGET_NOT_STANDARD_VENDOR_UNIT = "enablement-link-target-is-not-the-packaged-vendor-unit"
REASON_PARENT_CHAIN_UNVERIFIED = "enablement-parent-chain-is-not-a-verified-directory"
REASON_ENTRY_UNREADABLE = "enablement-entry-could-not-be-inspected"
REASON_UNLINK_REFUSED = "enablement-entry-could-not-be-removed"
REASON_ENTRY_STILL_PRESENT = "enablement-entry-is-still-present-after-removal"
REASON_ELIGIBLE = "standard-enablement-link-is-eligible"
REASON_STANDARD_ENABLEMENT_LINK_REMOVED = "standard-enablement-link-removed"

_PACKAGE_TOKEN = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")

_DIRECTORY_OPEN_FLAGS = (
    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
)
_LINK_REFUSAL_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
# Without link-refusing directory opens the whole verification below would be
# a no-op, so the policy refuses outright instead of acting on a weak check.
_CAN_VERIFY_PATHS = bool(getattr(os, "O_DIRECTORY", 0) and getattr(os, "O_NOFOLLOW", 0))

_UNTRIED = object()
_ROLE_AUTHORITY: Any = _UNTRIED


def _record(target_root, status, reason, *, state=ENTRY_STATE_UNVERIFIED, link_target=None):
    """One flat, serialisable report about one entry."""
    return {
        "status": status,
        "reason": reason,
        "entry": COCKPIT_ENABLE_ENTRY_RELATIVE,
        "target_root": _root_text(target_root),
        "state": state,
        "link_target": link_target,
    }


def _root_text(target_root):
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


def _close_chain(fds):
    for fd in reversed(fds):
        try:
            os.close(fd)
        except OSError:
            pass


def _open_verified_directory(root_text, parts):
    """Open ``parts`` beneath ``root_text``, refusing every link and non-directory.

    Returns ``(fds, problem)``; ``problem`` is None on success, otherwise
    ``"root-unavailable"``, ``"missing"`` or ``"unverified"``. A missing
    component means the entry cannot exist; an unverified one means the shape
    where the entry lives is not a trustworthy directory.
    """
    if not _CAN_VERIFY_PATHS:
        return [], "unverified"
    fds = []
    try:
        fds.append(os.open(root_text, _DIRECTORY_OPEN_FLAGS))
    except (OSError, ValueError):
        return fds, "root-unavailable"
    for part in parts:
        try:
            fds.append(os.open(part, _DIRECTORY_OPEN_FLAGS, dir_fd=fds[-1]))
        except (OSError, ValueError) as exc:
            if getattr(exc, "errno", None) == errno.ENOENT:
                return fds, "missing"
            return fds, "unverified"
    return fds, None


def inspect_cockpit_enablement(target_root):
    """Report the one enablement entry without mutating anything."""
    return _evaluate(target_root, remove=False)


def remove_cockpit_socket_enablement(target_root):
    """Unlink the enablement entry, and only when it is the standard vendor link."""
    return _evaluate(target_root, remove=True)


def _evaluate(target_root, *, remove):
    root_text = _root_text(target_root)
    if root_text is None or not os.path.isabs(root_text):
        return _record(target_root, STATUS_NOT_APPLIED, REASON_TARGET_ROOT_UNAVAILABLE)
    fds, problem = _open_verified_directory(root_text, COCKPIT_ENABLE_PARENT_PARTS)
    try:
        if problem is not None:
            if problem == "missing":
                return _record(root_text, STATUS_PRESERVED, REASON_ENTRY_ABSENT,
                               state=ENTRY_STATE_ABSENT)
            reason = (REASON_TARGET_ROOT_UNAVAILABLE if problem == "root-unavailable"
                      else REASON_PARENT_CHAIN_UNVERIFIED)
            return _record(root_text, STATUS_NOT_APPLIED, reason)
        parent_fd = fds[-1]
        try:
            entry_stat = os.lstat(COCKPIT_ENABLE_ENTRY_NAME, dir_fd=parent_fd)
        except FileNotFoundError:
            return _record(root_text, STATUS_PRESERVED, REASON_ENTRY_ABSENT,
                           state=ENTRY_STATE_ABSENT)
        except OSError:
            return _record(root_text, STATUS_NOT_APPLIED, REASON_ENTRY_UNREADABLE)
        if not stat.S_ISLNK(entry_stat.st_mode):
            return _record(root_text, STATUS_PRESERVED, REASON_ENTRY_NOT_A_SYMLINK,
                           state=ENTRY_STATE_NOT_A_SYMLINK)
        try:
            link_text = os.readlink(COCKPIT_ENABLE_ENTRY_NAME, dir_fd=parent_fd)
        except OSError:
            return _record(root_text, STATUS_NOT_APPLIED, REASON_ENTRY_UNREADABLE)
        if link_text not in COCKPIT_VENDOR_UNIT_TARGETS:
            return _record(root_text, STATUS_PRESERVED, REASON_LINK_TARGET_NOT_STANDARD_VENDOR_UNIT,
                           state=ENTRY_STATE_NON_STANDARD_LINK, link_target=link_text)
        if not remove:
            return _record(root_text, STATUS_APPLIED, REASON_ELIGIBLE,
                           state=ENTRY_STATE_STANDARD_LINK, link_target=link_text)
        try:
            os.unlink(COCKPIT_ENABLE_ENTRY_NAME, dir_fd=parent_fd)
        except OSError:
            return _record(root_text, STATUS_NOT_APPLIED, REASON_UNLINK_REFUSED,
                           state=ENTRY_STATE_STANDARD_LINK, link_target=link_text)
        try:
            os.lstat(COCKPIT_ENABLE_ENTRY_NAME, dir_fd=parent_fd)
        except FileNotFoundError:
            return _record(root_text, STATUS_APPLIED, REASON_STANDARD_ENABLEMENT_LINK_REMOVED,
                           state=ENTRY_STATE_REMOVED, link_target=link_text)
        except OSError:
            return _record(root_text, STATUS_NOT_APPLIED, REASON_ENTRY_UNREADABLE,
                           state=ENTRY_STATE_STANDARD_LINK, link_target=link_text)
        return _record(root_text, STATUS_NOT_APPLIED, REASON_ENTRY_STILL_PRESENT,
                       state=ENTRY_STATE_STANDARD_LINK, link_target=link_text)
    finally:
        _close_chain(fds)


def _role_authority():
    global _ROLE_AUTHORITY
    if _ROLE_AUTHORITY is _UNTRIED:
        try:
            from li.sidecar_mode import InstallRole as authority
        except ImportError:
            try:
                from sidecar_mode import InstallRole as authority
            except ImportError:
                authority = None
        _ROLE_AUTHORITY = authority
    return _ROLE_AUTHORITY


def classify_role(role):
    """Classify a role against the closed authority; never raise, never guess."""
    authority = _role_authority()
    if authority is None:
        return ROLE_INVALID
    if isinstance(role, authority):
        return ROLE_DESKTOP if role is authority.DESKTOP else ROLE_OTHER
    if type(role) is not str:
        return ROLE_INVALID
    parsed = authority.try_parse(role)
    if parsed is None:
        return ROLE_INVALID
    return ROLE_DESKTOP if parsed is authority.DESKTOP else ROLE_OTHER


def _desktop_role_gate(target_root, role):
    """Refuse or preserve before any filesystem action unless Desktop is proven."""
    if target_root is None:
        return _record(target_root, STATUS_NOT_APPLIED, REASON_NO_TARGET_ROOT_SELECTED)
    classification = classify_role(role)
    if classification == ROLE_INVALID:
        return _record(target_root, STATUS_NOT_APPLIED, REASON_ROLE_UNAVAILABLE)
    if classification == ROLE_OTHER:
        return _record(target_root, STATUS_PRESERVED, REASON_ROLE_NOT_DESKTOP)
    return None


def apply_finalization_desktop_default(target_root, *, role):
    """The Desktop-only default on an already-verified finalization target."""
    refusal = _desktop_role_gate(target_root, role)
    if refusal is not None:
        return refusal
    return remove_cockpit_socket_enablement(target_root)


def apply_post_apt_desktop_default(target_root, *, role, package_state_before_apt,
                                   service_policy_in_force):
    """The Desktop-only default after a successful guarded package transaction.

    ``package_state_before_apt`` must have been captured from the selected
    target before the transaction ran: a package that was already installed
    means an administrator already owns the enablement decision, and an
    unknown state is never treated as an absent one.
    """
    refusal = _desktop_role_gate(target_root, role)
    if refusal is not None:
        return refusal
    if package_state_before_apt == PACKAGE_INSTALLED:
        return _record(target_root, STATUS_PRESERVED, REASON_COCKPIT_INSTALLED_BEFORE_APT)
    if package_state_before_apt != PACKAGE_ABSENT:
        return _record(target_root, STATUS_NOT_APPLIED, REASON_INSTALLED_PACKAGE_STATE_UNAVAILABLE)
    if not service_policy_in_force:
        return _record(target_root, STATUS_NOT_APPLIED, REASON_SERVICE_POLICY_TRANSACTION_NOT_IN_FORCE)
    return remove_cockpit_socket_enablement(target_root)


def installed_package_state(target_root, *, package=COCKPIT_PACKAGE):
    """PACKAGE_INSTALLED, PACKAGE_ABSENT or PACKAGE_STATE_UNKNOWN for one package."""
    root_text = _root_text(target_root)
    if root_text is None or not os.path.isabs(root_text):
        return PACKAGE_STATE_UNKNOWN
    if type(package) is not str or not _PACKAGE_TOKEN.fullmatch(package):
        return PACKAGE_STATE_UNKNOWN
    fds, problem = _open_verified_directory(root_text, DPKG_STATUS_PARENT_PARTS)
    try:
        if problem is not None:
            return PACKAGE_STATE_UNKNOWN
        try:
            fd = os.open(DPKG_STATUS_NAME, _LINK_REFUSAL_FLAGS, dir_fd=fds[-1])
        except (OSError, ValueError):
            return PACKAGE_STATE_UNKNOWN
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode) or opened.st_size > DPKG_STATUS_SIZE_BOUND:
                return PACKAGE_STATE_UNKNOWN
            chunks = []
            total = 0
            while True:
                block = os.read(fd, _DPKG_READ_CHUNK)
                if not block:
                    break
                total += len(block)
                if total > DPKG_STATUS_SIZE_BOUND:
                    return PACKAGE_STATE_UNKNOWN
                chunks.append(block)
            body = b"".join(chunks)
        except OSError:
            return PACKAGE_STATE_UNKNOWN
        finally:
            os.close(fd)
        if len(body) != opened.st_size:
            return PACKAGE_STATE_UNKNOWN
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            return PACKAGE_STATE_UNKNOWN
        return _package_state_in_status(text, package)
    finally:
        _close_chain(fds)


def _package_state_in_status(text, package):
    """Read one package's dpkg hold state out of control-format paragraphs."""
    found = PACKAGE_ABSENT
    for paragraph in text.split("\n\n"):
        name = None
        status = None
        for line in paragraph.splitlines():
            if not line or line[0] in " \t":
                continue
            field, separator, value = line.partition(":")
            if not separator:
                return PACKAGE_STATE_UNKNOWN
            field = field.strip()
            if field == "Package":
                if name is not None:
                    return PACKAGE_STATE_UNKNOWN
                name = value.strip()
            elif field == "Status":
                if status is not None:
                    return PACKAGE_STATE_UNKNOWN
                status = value.split()
        if name is None:
            continue
        if status is None or len(status) != 3:
            return PACKAGE_STATE_UNKNOWN
        if name == package and status[2] != "not-installed":
            # Any other state still owns enablement state, so it is a choice.
            return PACKAGE_INSTALLED
    return found
