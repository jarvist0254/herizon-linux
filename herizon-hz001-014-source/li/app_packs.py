"""Allowlisted offline app-pack catalog and installer for Herizon Linux.

Installation pins each package to the exact version recorded in the
validated frozen app-pack-versions.tsv table shipped inside the offline
cache; if the table is absent, malformed, or drifted from the catalog,
installation fails closed before any package is requested.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
from pathlib import Path
from typing import Any, Callable, Iterator


CATALOG_PATH = Path(__file__).resolve().parents[1] / "os_image" / "app_catalog.json"
DEFAULT_CACHE = Path("/var/cache/herizon/app-packs")
FROZEN_VERSIONS_FILENAME = "app-pack-versions.tsv"
SERVICE_POLICY_PATH = Path("/usr/sbin/policy-rc.d")
SERVICE_POLICY_LOCK_PATH = Path("/run/lock/herizon-app-pack-policy.lock")
_SERVICE_POLICY_ENV = "HERIZON_APP_PACK_POLICY_TOKEN"
_ROOT_UID = 0
_POLICY_MODE = 0o755
_POLICY_STAGING_MODE = 0o700
_LOCK_MODE = 0o600
_INHERITED_POLICY_BODY = b"#!/bin/sh\nexit 101\n"
_PACKAGE = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")
_VERSION_TOKEN = re.compile(r"^[A-Za-z0-9.+:~-]+$")


def load_catalog(path: str | Path = CATALOG_PATH) -> dict[str, Any]:
    """Load and validate the static catalog before exposing package names."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    count = data.get('selection_count')
    if data.get("schema_version") != 1 or type(count) is not int or not 1 <= count <= 512:
        raise ValueError("unsupported or incomplete app catalog")
    packs = data.get("packs")
    entries = data.get("entries")
    if not isinstance(packs, dict) or not isinstance(entries, list):
        raise ValueError("catalog packs and entries are required")
    if len(entries) != count:
        raise ValueError("catalog count must match its direct package selections")
    names: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("catalog entry must be an object")
        name, pack = entry.get("name"), entry.get("pack")
        if not isinstance(name, str) or not _PACKAGE.fullmatch(name):
            raise ValueError("invalid Debian binary package name")
        if name in names:
            raise ValueError(f"duplicate direct package selection: {name}")
        names.add(name)
        if pack not in packs or bool(entry.get("core")) != (pack == "core"):
            raise ValueError(f"invalid pack assignment for {name}")
    if not any(e["pack"] == "core" for e in entries):
        raise ValueError("catalog has no core packages")
    return data


def list_packs(catalog: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return pack labels and counts for a UI; core is listed but not selectable."""
    data = catalog or load_catalog()
    return [
        {
            "id": pack,
            "label": description,
            "core": pack == "core",
            "count": sum(1 for entry in data["entries"] if entry["pack"] == pack),
        }
        for pack, description in data["packs"].items()
    ]


def packages_for_pack(pack: str, catalog: dict[str, Any] | None = None) -> list[str]:
    """Resolve exactly one known optional pack to its direct allowlisted packages."""
    data = catalog or load_catalog()
    if not isinstance(pack, str) or pack not in data["packs"] or pack == "core":
        raise ValueError("select one available optional app pack")
    return [entry["name"] for entry in data["entries"] if entry["pack"] == pack]


def load_frozen_versions(
    cache_root: str | Path = DEFAULT_CACHE,
    catalog: dict[str, Any] | None = None,
) -> dict[tuple[str, str], str]:
    """Load and validate the frozen app-pack-versions.tsv pin table.

    Mirrors the installer-side validation (install_frozen_app_pack_cache):
    UTF-8 strict, canonical LF lines, exact header, 3-column rows, known
    optional packs only, valid package/version tokens, no duplicate keys,
    and an exact key match against the catalog's optional direct entries.
    Returns the table keyed by (pack, package) with versions in TSV row order.
    """
    data = catalog or load_catalog()
    path = Path(cache_root) / FROZEN_VERSIONS_FILENAME
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise FileNotFoundError(
            f"frozen versions table is missing from offline cache: {path}"
        ) from None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("frozen versions table must be UTF-8") from exc
    if "\r" in text or not text.endswith("\n"):
        raise ValueError("frozen versions table must use canonical LF lines")
    lines = text.splitlines()
    if not lines or lines[0] != "pack\tpackage\tversion":
        raise ValueError("frozen versions table header mismatch")
    optional_direct = {
        (entry["pack"], entry["name"]) for entry in data["entries"] if not entry["core"]
    }
    versions: dict[tuple[str, str], str] = {}
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) != 3:
            raise ValueError("malformed frozen versions table row")
        pack, package, version = parts
        if pack not in data["packs"] or pack == "core":
            raise ValueError(f"unknown pack in frozen versions table: {pack}")
        if not _PACKAGE.fullmatch(package) or not _VERSION_TOKEN.fullmatch(version):
            raise ValueError(f"invalid package or version token: {package}={version}")
        key = (pack, package)
        if key in versions:
            raise ValueError(f"duplicate frozen version row: {pack}\t{package}")
        versions[key] = version
    if set(versions) != optional_direct:
        raise ValueError("frozen versions table keys differ from catalog")
    return versions


def versions_for_pack(
    pack: str,
    *,
    catalog: dict[str, Any] | None = None,
    cache_root: str | Path = DEFAULT_CACHE,
    versions: dict[tuple[str, str], str] | None = None,
) -> list[str]:
    """Resolve one pack's pinned rows to name=version install tokens.

    Tokens follow the TSV row order of the frozen table. A preloaded
    ``versions`` table bypasses the file read entirely.
    """
    packages_for_pack(pack, catalog)  # raise for core/unknown packs first
    table = load_frozen_versions(cache_root, catalog) if versions is None else versions
    return [
        f"{package}={version}"
        for (found_pack, package), version in table.items()
        if found_pack == pack
    ]


class ServicePolicyError(RuntimeError):
    """The temporary Debian service policy could not be safely installed or removed."""


def _process_uid() -> int:
    return os.geteuid() if hasattr(os, "geteuid") else -1


def _stat_uid(st: os.stat_result) -> int:
    return getattr(st, "st_uid", -1)


def _stat_mode(st: os.stat_result) -> int:
    return stat.S_IMODE(st.st_mode)


def _set_root_owner(fd: int) -> None:
    if not hasattr(os, "fchown"):
        raise ServicePolicyError("cannot verify root ownership on this platform")
    os.fchown(fd, _ROOT_UID, 0)


def _set_file_mode(fd: int, mode: int) -> None:
    os.fchmod(fd, mode)


def _set_path_mode(path: Path, mode: int) -> None:
    os.chmod(path, mode, follow_symlinks=False)


def _nofollow_flag() -> int:
    return getattr(os, "O_NOFOLLOW", 0)


def _secure_directory_chain(path: Path) -> None:
    """Require each existing directory parent to be a root-owned real directory."""
    resolved = Path(path)
    chain = list(reversed((resolved, *resolved.parents)))
    for directory in chain:
        try:
            st = directory.lstat()
        except OSError as exc:
            raise ServicePolicyError(f"trusted service-policy parent unavailable: {directory}") from exc
        if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):
            raise ServicePolicyError(f"trusted service-policy parent is not a real directory: {directory}")
        if _stat_uid(st) != _ROOT_UID:
            raise ServicePolicyError(f"trusted service-policy parent is not root-owned: {directory}")
        mode = _stat_mode(st)
        sticky_shared = bool(mode & stat.S_ISVTX) and bool(mode & 0o002)
        if mode & 0o022 and not sticky_shared:
            raise ServicePolicyError(f"trusted service-policy parent is group/world writable: {directory}")


def _read_open_file(path: Path, expected: os.stat_result | None = None) -> tuple[os.stat_result, bytes]:
    flags = os.O_RDONLY | _nofollow_flag() | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ServicePolicyError(f"cannot open service-policy file without following links: {path}") from exc
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise ServicePolicyError(f"service-policy path is not a regular file: {path}")
        if expected is not None and (opened.st_dev, opened.st_ino) != (expected.st_dev, expected.st_ino):
            raise ServicePolicyError(f"service-policy identity changed: {path}")
        chunks: list[bytes] = []
        while True:
            block = os.read(fd, 65536)
            if not block:
                break
            chunks.append(block)
        return opened, b"".join(chunks)
    finally:
        os.close(fd)


def _validate_root_policy_file(
    path: Path, expected_sha256: str | None, expected_stat: os.stat_result | None = None
) -> bytes:
    try:
        st = path.lstat()
    except OSError as exc:
        raise ServicePolicyError(f"service policy is missing or unreadable: {path}") from exc
    if not stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
        raise ServicePolicyError("service policy must be a non-symlink regular file")
    if _stat_uid(st) != _ROOT_UID:
        raise ServicePolicyError("service policy must be root-owned")
    if _stat_mode(st) != _POLICY_MODE or not (_stat_mode(st) & 0o111):
        raise ServicePolicyError("service policy must have exact executable mode 0755")
    opened, body = _read_open_file(path, expected_stat or st)
    if _stat_uid(opened) != _ROOT_UID or _stat_mode(opened) != _POLICY_MODE:
        raise ServicePolicyError("service policy ownership or mode changed while opening")
    if expected_sha256 is not None and hashlib.sha256(body).hexdigest() != expected_sha256:
        raise ServicePolicyError("service policy content hash changed")
    return body


def _create_owned_file(path: Path, body: bytes, mode: int) -> os.stat_result:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _nofollow_flag() | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags, mode)
    except FileExistsError as exc:
        if path == SERVICE_POLICY_LOCK_PATH:
            raise ServicePolicyError("another app-pack install holds the service-policy transaction lock") from exc
        raise ServicePolicyError(f"refusing existing transaction file: {path}") from exc
    except OSError as exc:
        raise ServicePolicyError(f"cannot create transaction file: {path}") from exc
    created = os.fstat(fd)
    try:
        _set_root_owner(fd)
        _set_file_mode(fd, mode)
        view = memoryview(body)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise ServicePolicyError(f"short write creating transaction file: {path}")
            view = view[written:]
        os.fsync(fd)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or _stat_uid(st) != _ROOT_UID or _stat_mode(st) != mode:
            raise ServicePolicyError(f"created transaction file failed ownership/mode validation: {path}")
        return st
    except BaseException:
        os.close(fd)
        try:
            current = path.lstat()
            # O_EXCL established this exact inode as ours. If setup later fails
            # (including owner/mode validation), remove only that still-regular
            # inode. Owner/mode may be the reason setup failed; requiring them
            # here would strand the lock. A replaced path remains untouched.
            if ((current.st_dev, current.st_ino) == (created.st_dev, created.st_ino)
                    and stat.S_ISREG(current.st_mode)):
                path.unlink()
        except OSError:
            pass
        raise
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _remove_owned_file(path: Path, original: os.stat_result, expected_body: bytes, mode: int) -> None:
    try:
        current, body = _read_open_file(path, original)
    except ServicePolicyError as exc:
        raise ServicePolicyError(f"cleanup refused for changed or replaced transaction file: {path}") from exc
    if (_stat_uid(current) != _ROOT_UID or _stat_mode(current) != mode
            or body != expected_body):
        raise ServicePolicyError(f"cleanup refused for changed transaction file: {path}")
    try:
        path.unlink()
    except OSError as exc:
        raise ServicePolicyError(f"cleanup could not remove owned transaction file: {path}") from exc


@contextlib.contextmanager
def _service_policy_guard() -> Iterator[str | None]:
    """Deny service starts during this APT child, preserving a verified global guard."""
    if _process_uid() != _ROOT_UID:
        raise ServicePolicyError("service policy setup requires root authorization")
    _secure_directory_chain(SERVICE_POLICY_PATH.parent)
    _secure_directory_chain(SERVICE_POLICY_LOCK_PATH.parent)
    token = secrets.token_hex(32)
    lock_body = f"pid={os.getpid()} token={token}\n".encode("ascii")
    lock_stat = _create_owned_file(SERVICE_POLICY_LOCK_PATH, lock_body, _LOCK_MODE)
    operation_error: BaseException | None = None
    try:
        if os.path.lexists(SERVICE_POLICY_PATH):
            # The current live ISO inherits this exact root-owned system policy.
            # Reuse it without modifying it; refuse all other existing policies.
            inherited_stat = SERVICE_POLICY_PATH.lstat()
            inherited_hash = hashlib.sha256(_INHERITED_POLICY_BODY).hexdigest()
            try:
                body = _validate_root_policy_file(SERVICE_POLICY_PATH, inherited_hash, inherited_stat)
                if body != _INHERITED_POLICY_BODY:
                    raise ServicePolicyError("content differs from the verified inherited deny policy")
            except ServicePolicyError as exc:
                raise ServicePolicyError(
                    f"policy-rc.d already exists and is not the verified inherited deny policy: {exc}"
                ) from exc
            try:
                yield None
            except BaseException as original:
                try:
                    _validate_root_policy_file(SERVICE_POLICY_PATH, inherited_hash, inherited_stat)
                except ServicePolicyError as drift:
                    if hasattr(original, "add_note"):
                        original.add_note(f"inherited service policy changed during transaction: {drift}")
                raise
            else:
                _validate_root_policy_file(SERVICE_POLICY_PATH, inherited_hash, inherited_stat)
            return

        policy_body = (
            "#!/bin/sh\n"
            f"if [ \"${{{_SERVICE_POLICY_ENV}-}}\" = \"{token}\" ]; then\n"
            "    exit 101\n"
            "fi\n"
            "exit 0\n"
        ).encode("ascii")
        temp_path = SERVICE_POLICY_PATH.with_name(f".policy-rc.d.herizon-{token}.tmp")
        temp_stat = _create_owned_file(temp_path, policy_body, _POLICY_STAGING_MODE)
        policy_stat = None
        policy_cleanup_mode = _POLICY_STAGING_MODE
        try:
            # Hard-link publication is atomic and cannot overwrite an existing policy.
            try:
                os.link(temp_path, SERVICE_POLICY_PATH, follow_symlinks=False)
            except FileExistsError as exc:
                raise ServicePolicyError("policy-rc.d appeared during setup; leaving it untouched") from exc
            # The link now exists and is the same inode we created. Seed the
            # cleanup identity before any path metadata lookup can fail.
            policy_stat = temp_stat
            policy_stat = SERVICE_POLICY_PATH.lstat()
            if (policy_stat.st_dev, policy_stat.st_ino) != (temp_stat.st_dev, temp_stat.st_ino):
                raise ServicePolicyError("published service policy identity differs from our staged file")
            _set_path_mode(SERVICE_POLICY_PATH, _POLICY_MODE)
            policy_cleanup_mode = _POLICY_MODE
            policy_stat = SERVICE_POLICY_PATH.lstat()
        except BaseException as original:
            if policy_stat is not None:
                try:
                    _remove_owned_file(SERVICE_POLICY_PATH, policy_stat, policy_body, policy_cleanup_mode)
                except ServicePolicyError as cleanup_error:
                    if hasattr(original, "add_note"):
                        original.add_note(f"partial service-policy cleanup refused: {cleanup_error}")
            raise
        finally:
            try:
                temp_now = temp_path.lstat()
                if (temp_now.st_dev, temp_now.st_ino) == (temp_stat.st_dev, temp_stat.st_ino):
                    temp_path.unlink()
            except FileNotFoundError:
                pass
            except OSError as cleanup_error:
                failure = ServicePolicyError(f"temporary service-policy cleanup failed: {temp_path}")
                # A temp unlink failure occurs after publication. Remove the
                # public path only through the existing identity/body/mode
                # guard; an inherited, replaced, or drifted policy is preserved.
                if policy_stat is not None:
                    try:
                        _remove_owned_file(
                            SERVICE_POLICY_PATH, policy_stat, policy_body, policy_cleanup_mode
                        )
                    except ServicePolicyError as policy_cleanup_error:
                        if hasattr(failure, "add_note"):
                            failure.add_note(f"published service-policy cleanup refused: {policy_cleanup_error}")
                raise failure from cleanup_error

        try:
            _validate_root_policy_file(SERVICE_POLICY_PATH, hashlib.sha256(policy_body).hexdigest(), policy_stat)
            yield token
        except BaseException as original:
            try:
                _remove_owned_file(SERVICE_POLICY_PATH, policy_stat, policy_body, policy_cleanup_mode)
            except ServicePolicyError as cleanup_error:
                if hasattr(original, "add_note"):
                    original.add_note(str(cleanup_error))
            raise
        else:
            _remove_owned_file(SERVICE_POLICY_PATH, policy_stat, policy_body, policy_cleanup_mode)
    except BaseException as exc:
        operation_error = exc
        raise
    finally:
        try:
            _remove_owned_file(SERVICE_POLICY_LOCK_PATH, lock_stat, lock_body, _LOCK_MODE)
        except ServicePolicyError as cleanup_error:
            if operation_error is not None:
                if hasattr(operation_error, "add_note"):
                    operation_error.add_note(f"transaction lock cleanup refused: {cleanup_error}")
            else:
                raise


def install_pack(
    pack: str,
    *,
    catalog: dict[str, Any] | None = None,
    cache_root: str | Path = DEFAULT_CACHE,
    runner: Callable[..., Any] = subprocess.run,
    versions: dict[tuple[str, str], str] | None = None,
) -> Any:
    """Install a user-selected pack using only its offline APT cache.

    No command-line options or arbitrary package names are accepted from callers;
    only the exact versions pinned in the validated app-pack-versions.tsv table
    are requested, and a missing, malformed, or drifted table fails closed before
    any package is requested. APT is forced offline and uses the standard dpkg
    database. Package maintainer scripts may configure packages, while Debian's
    policy-rc.d integration blocks automatic service start requests during
    package installation. The caller owns root authorization, and cancellation
    (Ctrl-C / KeyboardInterrupt) propagates because nothing here catches it.
    """
    packages = packages_for_pack(pack, catalog)
    archive_dir = Path(cache_root) / pack
    if not archive_dir.is_dir() or not any(archive_dir.glob("*.deb")):
        raise FileNotFoundError(f"offline cache is missing for selected pack: {pack}")
    table = load_frozen_versions(cache_root, catalog) if versions is None else versions
    tokens = versions_for_pack(pack, catalog=catalog, cache_root=cache_root, versions=table)
    command = [
        "apt-get",
        "--no-download",
        "--yes",
        "--no-install-recommends",
        "-o",
        f"Dir::Cache::archives={archive_dir}/",
        "install",
        *tokens,
    ]
    # Do not forward a GUI process's credential/session environment to dpkg
    # maintainer scripts. APT needs only a fixed system PATH and these controls.
    env = {
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "DEBIAN_FRONTEND": "noninteractive",
        "SYSTEMD_OFFLINE": "1",
    }
    with _service_policy_guard() as policy_token:
        if policy_token is not None:
            env[_SERVICE_POLICY_ENV] = policy_token
        return runner(
            command,
            check=True,
            text=True,
            env=env,
        )
