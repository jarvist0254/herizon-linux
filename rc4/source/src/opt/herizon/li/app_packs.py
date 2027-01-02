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

try:
    from li.app_data_paths import INSTALLED_CATALOG_PATH, default_asset_path
except ImportError:  # flat deployment import surface
    from app_data_paths import INSTALLED_CATALOG_PATH, default_asset_path


try:
    from li import desktop_service_policy, rc_offline
except ImportError:  # flat deployment import surface
    import desktop_service_policy, rc_offline


CATALOG_PATH = Path(__file__).resolve().parents[1] / "os_image" / "app_catalog.json"
CAPTURED_CATALOG_PATH = Path(__file__).resolve().parents[1] / "app-packs" / "catalog.json"
DEFAULT_CACHE = Path("/var/cache/herizon/app-packs")
FROZEN_VERSIONS_FILENAME = "app-pack-versions.tsv"
# The additive managed-debian extension surfaces. These mirror the fixed paths the
# build stage emits (os_image/app_artifact_packages.py); a test asserts they match.
EXTENSIONS_FILENAME = "app-pack-extensions.json"
EXTENSION_VERSIONS_FILENAME = "app-pack-extensions-versions.tsv"
EXTENSION_VERSIONS_HEADER = "pack\tpackage\tversion"
REPOSITORY_SUBDIR = "dists"
MANAGED_SOURCES_STANZA_PATH = "/etc/apt/sources.list.d/herizon-app-packs.sources"
MANAGED_KEYRING_PATH = "/etc/apt/keyrings/herizon-app-packs.gpg"
MANAGED_KEYRING_SHA256 = "9df4bedbe1e097e3a75227a7182a4baeb309793c4455b0eddd73d5e5204d6dd3"
MANAGED_SIGNER = "21954B1E58B05EF3356A93D287BABE8C9E63828C"
# Anything that would make APT install unauthenticated data is refused outright.
_FORBIDDEN_APT_MARKERS = ("trusted=yes", "allowinsecurerepositories",
                          "allowunauthenticated", "allowweakrepositories",
                          "verify=false", "check-valid-until=no")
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


def _is_default_cache(path: str | Path) -> bool:
    """Aliases of the installed cache must use its fixed offline boundary."""
    return Path(path).resolve() == DEFAULT_CACHE.resolve()


def _cache_root(path: str | Path) -> Path:
    return DEFAULT_CACHE if _is_default_cache(path) else Path(path)


def load_catalog(path: str | Path | None = None) -> dict[str, Any]:
    """Load and validate the static catalog before exposing package names."""
    selected = default_asset_path((CATALOG_PATH, CAPTURED_CATALOG_PATH), INSTALLED_CATALOG_PATH) if path is None else Path(path)
    data = json.loads(selected.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("app catalog must be a JSON object")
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


def _service_policy_transaction_in_force() -> bool:
    """True only while this transaction's own lock entry is still exactly in place.

    The guard creates that entry before yielding and removes it when the
    transaction ends, so its continued presence is what a caller uses to prove
    the deny-policy is still published around a post-installation step.
    """
    try:
        current = SERVICE_POLICY_LOCK_PATH.lstat()
    except OSError:
        return False
    return stat.S_ISREG(current.st_mode)


def install_pack(
    pack: str,
    *,
    catalog: dict[str, Any] | None = None,
    cache_root: str | Path = DEFAULT_CACHE,
    runner: Callable[..., Any] = subprocess.run,
    versions: dict[tuple[str, str], str] | None = None,
    target_root: str | os.PathLike | None = None,
    role: Any = None,
    desktop_default_status: dict[str, Any] | None = None,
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

    A caller that also selects an already-verified installation root and its
    installation role receives the fresh-Desktop service default: whether the
    exact package was absent from that target's own installed-package database
    is captured *before* APT runs, and only an absent-before-installation result
    plus a validated Desktop role selects the default, which is then applied
    after APT succeeds while this guard is still in force. The outcome is
    recorded in ``desktop_default_status``; the installed-package database of
    any other root is never read, and nothing here changes the install contract
    above.
    """
    packages = packages_for_pack(pack, catalog)
    root = _cache_root(cache_root)
    archive_dir = root / pack
    if not archive_dir.is_dir() or not any(archive_dir.glob("*.deb")):
        raise FileNotFoundError(f"offline cache is missing for selected pack: {pack}")
    table = load_frozen_versions(root, catalog) if versions is None else versions
    tokens = versions_for_pack(pack, catalog=catalog, cache_root=root, versions=table)
    command = [
        "apt-get",
        "--no-download",
        "--no-remove",
        "--yes",
        "--no-install-recommends",
        "-o",
        f"Dir::Cache::archives={archive_dir}/",
        "install",
        *tokens,
    ]
    if _is_default_cache(root):
        rc_offline.check({pack})
        command = rc_offline.command(archive_dir, tokens)
    # Do not forward a GUI process's credential/session environment to dpkg
    # maintainer scripts. APT needs only a fixed system PATH and these controls.
    env = {
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "DEBIAN_FRONTEND": "noninteractive",
        "SYSTEMD_OFFLINE": "1",
    }
    package_state_before_apt = (
        desktop_service_policy.installed_package_state(target_root)
        if target_root is not None
        else None
    )
    with _service_policy_guard() as policy_token:
        if policy_token is not None:
            env[_SERVICE_POLICY_ENV] = policy_token
        result = runner(
            command,
            check=True,
            text=True,
            env=env,
        )
        # APT succeeded and the guard that published the deny policy is still
        # the one in force, so the Desktop default may act now. A transaction
        # that fails or is cancelled never reaches this line.
        status = desktop_service_policy.apply_post_apt_desktop_default(
            target_root,
            role=role,
            package_state_before_apt=package_state_before_apt,
            service_policy_in_force=_service_policy_transaction_in_force(),
        )
        if desktop_default_status is not None:
            desktop_default_status.update(status)
        return result


# ===========================================================================
# App Packs vNext: deterministic composition, verified closures, honest plans.
#
# Everything above is the frozen Debian pack installer contract preserved
# verbatim for existing catalogs, receipts and callers. The functions below are
# strictly additive: they resolve Essential/capability/profession selections
# through li.app_pack_sources, deduplicate by actual artifact identity, and
# refuse incomplete/mixed/wrong-architecture/corrupt closures BEFORE any effect.
# Plan/inspect calls are offline and read-only; installation still requires the
# caller's explicit confirmation and root authorization, and reuses the same
# SEC01 service-policy guard and pinned, no-download APT discipline.
# ===========================================================================


def _import_app_pack_sources():
    try:
        from li import app_pack_sources
    except ImportError:  # flat deployment import surface
        import app_pack_sources
    return app_pack_sources


def load_sources_lock(path: str | os.PathLike | None = None) -> dict[str, Any]:
    """Load and schema-validate the vNext source/trust lock (no network)."""
    sources = _import_app_pack_sources()
    return sources.load_sources_lock(path) if path is not None else sources.load_sources_lock()


def validate_vnext(
    catalog: dict[str, Any] | None = None,
    *,
    lock: dict[str, Any] | None = None,
    catalog_path: str | os.PathLike | None = None,
    lock_path: str | os.PathLike | None = None,
) -> dict[str, Any]:
    """Cross-validate catalog + source lock: schemas, identity, references,
    graph cycles and trust rules. Never mutates, never touches the network."""
    sources = _import_app_pack_sources()
    cat = catalog if catalog is not None else (
        load_catalog(catalog_path) if catalog_path is not None else sources.load_catalog_with_vnext())
    lk = lock if lock is not None else (
        sources.load_sources_lock(lock_path) if lock_path is not None else sources.load_sources_lock())
    return sources.validate_catalog_and_lock(cat, lk)


def compose_frozen_versions(
    table: dict[tuple[str, str], str],
    packs: list[str],
    *,
    catalog: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Project a frozen versions table onto one composition's packs.

    Returns a ``{package_name: (pack, version)}`` mapping. A package requested
    through two packs whose pinned versions disagree is a mixed selection and is
    refused before any effect (a package name belongs to exactly one pack in the
    frozen catalog, so this is a defensive integrity check).
    """
    allowed = set(packs)
    composed: dict[str, tuple[str, str]] = {}
    for (pack, package), version in table.items():
        if pack not in allowed:
            continue
        prior = composed.get(package)
        if prior is not None and prior[1] != version:
            raise ValueError(
                f"mixed version for {package}: {prior[0]}={prior[1]} vs {pack}={version}")
        composed[package] = (pack, version)
    return composed


def _file_sha256(path):
    """Constant memory even for multi-hundred-megabyte offline .deb files."""
    return rc_offline.file_sha256(Path(path))


def _artifact_manifest(archive_dir: Path) -> Path | None:
    for path in (archive_dir.parent / "artifact-manifest.json", archive_dir / "artifact-manifest.json"):
        if path.is_symlink():
            raise ValueError("artifact manifest must not be a symlink")
        if path.is_file():
            return path
        if path.exists():
            raise ValueError("artifact manifest must be a regular file")
    return None


def _artifact_identity(archive_dir: Path, package: str, *, version: str | None = None,
                       host_architecture: str | None = None) -> tuple[str | None, str | None]:
    """Return (sha256, architecture) for a package's staged .deb, if present.

    The offline cache is laid out as ``<cache_root>/<pack>/<file>.deb``. When an
    ``artifact-manifest.json`` records a package's sha256/architecture it is
    trusted for verification; otherwise the archive file's bytes are hashed and
    the architecture is read from a trailing ``_<arch>.deb`` filename.
    """
    manifest = _artifact_manifest(archive_dir)
    entry: dict[str, Any] = {}
    if manifest is not None:
        recorded = json.loads(manifest.read_text(encoding="utf-8"))
        entry = recorded.get(package, {}) if isinstance(recorded, dict) else {}
        if not isinstance(entry,dict):
            raise ValueError("invalid artifact manifest entry")
    sha = entry.get("sha256")
    arch = entry.get("architecture")
    if sha is None and manifest is None:
        deb = _find_deb(archive_dir, package, version=version, host_architecture=host_architecture)
        if deb is not None:
            sha = _file_sha256(deb)
            arch = arch or _arch_from_filename(deb.name)
    return sha, arch


def _find_deb(archive_dir: Path, package: str, *, version: str | None = None,
              host_architecture: str | None = None) -> Path | None:
    if not _PACKAGE.fullmatch(package) or (version is not None and not _VERSION_TOKEN.fullmatch(version)):
        return None
    candidates = []
    prefix = package + "_"
    for path in archive_dir.glob(prefix + "*.deb"):
        if path.is_symlink() or not path.is_file():
            continue
        encoded, separator, arch = path.name[len(prefix):-4].rpartition('_')
        if not separator or not re.fullmatch(r'[a-z0-9][a-z0-9-]*', arch):
            continue
        if version is not None and encoded.replace('%3A','%3a') != version.replace(':', '%3a'):
            continue
        candidates.append((path,arch))
    if host_architecture is not None:
        compatible = [path for path,arch in candidates if arch in ('all',host_architecture)]
        if compatible:
            return compatible[0] if len(compatible)==1 else None
    return candidates[0][0] if len(candidates)==1 else None


def _arch_from_filename(name: str) -> str | None:
    if not name.endswith(".deb"):
        return None
    stem = name[:-4]
    parts = stem.rsplit("_", 1)
    return parts[1] if len(parts) == 2 else None


def _verify_composed_closure(
    *,
    composed: dict[str, tuple[str, str]],
    catalog: dict[str, Any],
    cache_root: Path,
    host_architecture: str | None,
    manifest_present: bool,
) -> dict[str, Any]:
    """Verify every composed Debian artifact before any effect. Fails closed.

    Collects, without raising on the first issue so the report is complete:
    incomplete (archive absent), corrupt (hash mismatch against the recorded
    pin), mixed (same name, conflicting pin), wrong-architecture, and unproven
    architecture. Refusal to install is decided by the caller from these lists.
    """
    pack_of = {entry["name"]: entry["pack"] for entry in catalog["entries"]}
    incomplete: list[str] = []
    corrupt: list[str] = []
    wrong_arch: list[str] = []
    arch_unknown: list[str] = []
    hashes: dict[str, str] = {}
    for package in sorted(composed):
        pack, version = composed[package]
        archive_dir = cache_root / pack
        if pack_of.get(package) != pack:
            raise ValueError(f"composition references {package} outside its catalog pack {pack_of.get(package)!r}")
        deb = _find_deb(archive_dir, package, version=version, host_architecture=host_architecture)
        if deb is None:
            incomplete.append(package)
            continue
        manifest = _artifact_manifest(archive_dir)
        if manifest is None:
            # There is no independent pin in a custom cache without a manifest;
            # hash only once and keep the legacy filename-based architecture.
            recorded_sha, recorded_arch = None, None
        else:
            recorded_sha, recorded_arch = _artifact_identity(archive_dir, package, version=version,
                                                              host_architecture=host_architecture)
        if (manifest is not None and (not isinstance(recorded_sha,str) or
                not re.fullmatch(r'[a-f0-9]{64}',recorded_sha))):
            corrupt.append(package)
            continue
        actual = _file_sha256(deb)
        if recorded_sha is not None and recorded_sha != actual:
            corrupt.append(package)
            continue
        hashes[package] = actual
        arch = _arch_from_filename(deb.name) or recorded_arch
        if recorded_arch and arch != recorded_arch:
            corrupt.append(package)
            hashes.pop(package,None)
            continue
        if arch in (None, ""):
            if manifest_present:
                arch_unknown.append(package)
                hashes.pop(package,None)
            # No manifest: filename-derived arch is authoritative; skip strict check.
        elif arch != "all" and host_architecture is not None and arch != host_architecture:
            wrong_arch.append(package)
            hashes.pop(package,None)
    unique_hashes = set(hashes.values())
    return {
        "verified_packages": sorted(hashes),
        "unique_artifact_hashes": len(unique_hashes),
        "duplicate_artifacts": len(hashes) - len(unique_hashes),
        "incomplete": incomplete,
        "corrupt": corrupt,
        "wrong_architecture": wrong_arch,
        "architecture_unproven": arch_unknown,
    }


def plan_composition(
    kind: str,
    ident: str,
    *,
    catalog: dict[str, Any] | None = None,
    lock: dict[str, Any] | None = None,
    cache_root: str | Path | None = DEFAULT_CACHE,
    selections: dict[str, Any] | None = None,
    host_architecture: str | None = None,
    versions: dict[tuple[str, str], str] | None = None,
    extensions: dict[str, Any] | None = None,
    extension_versions: dict[tuple[str, str], str] | None = None,
    require_complete: bool = True,
    target_root: str | os.PathLike | None = None,
) -> dict[str, Any]:
    """Build an exact, offline, read-only plan for a composition.

    Required applications are all-or-nothing for every layer - essential, capability
    and profession alike, including callers using ``require_complete=False``. If any
    required application has no verified install closure, ``install_allowed`` is false
    and the refusal names those identities. Reference-only and download-only rows
    remain explicitly outside this installation's scope.
    

    Resolves the selection deterministically through li.app_pack_sources, then
    checks the offline cache and frozen version table. Signature verification
    runs a local, read-only verifier; planning neither installs nor downloads.
    ``read_only`` and ``consent_required`` are always true, and the plan refuses
    anything that is not actually available as a verified offline closure.
    """
    sources = _import_app_pack_sources()
    cat = catalog if catalog is not None else sources.load_catalog_with_vnext()
    lk = lock if lock is not None else sources.load_sources_lock()
    root = _cache_root(cache_root) if cache_root is not None else None
    table = versions if versions is not None else load_frozen_versions(root or DEFAULT_CACHE, cat)
    validated = _validated_extensions(extensions, cat, lk, root, host_architecture, target_root=target_root)
    resolver = sources.Resolver(cat, lk, table, host_architecture=host_architecture,
                                extensions=(validated or {}).get("by_app"))
    resolution = resolver.resolve(kind, ident, selections=selections)

    # Project the resolver's offline packages onto pack/version selections.
    offline_names = set(resolution["debian"]["offline_packages"])
    tokens_by_pack: dict[str, list[str]] = {}
    composed_map: dict[str, tuple[str, str]] = {}
    for (pack, package), version in table.items():
        if package in offline_names and package not in composed_map:
            composed_map[package] = (pack, version)
    for package, (pack, version) in composed_map.items():
        tokens_by_pack.setdefault(pack, [])
        token = f"{package}={version}"
        if token not in tokens_by_pack[pack]:
            tokens_by_pack[pack].append(token)
    for pack in tokens_by_pack:
        tokens_by_pack[pack].sort()

    plan = dict(resolution)
    plan["debian"]["tokens_by_pack"] = {p: tokens_by_pack[p] for p in sorted(tokens_by_pack)}
    plan["contributing_packs"] = sorted(tokens_by_pack)
    plan["installable_offline"] = sorted(composed_map)

    # Offline cache availability and integrity checks (never a download).
    refusals = list(plan.get("refusals", []))
    managed_map: dict[str, tuple[str, str]] = {}
    for record in resolution["managed"]["records"]:
        managed_map[record["package"]] = (record["pack"], record["version"])
    snapshot_ok = True
    if root is not None and _is_default_cache(root) and (composed_map or managed_map):
        try:
            rc_offline.check(set(tokens_by_pack), managed=bool(managed_map))
        except (OSError,ValueError,TypeError,KeyError):
            refusals.append("the installed offline snapshot failed verification")
            snapshot_ok = False
    manifest_present = bool(root and (root / "artifact-manifest.json").is_file())
    verification: dict[str, Any] | None = None
    if root is not None and composed_map and snapshot_ok:
        verification = _verify_composed_closure(
            composed=composed_map, catalog=cat, cache_root=root,
            host_architecture=host_architecture, manifest_present=manifest_present)
        if verification["incomplete"]:
            refusals.append("offline cache is incomplete for: " + ", ".join(verification["incomplete"]))
        if verification["corrupt"]:
            refusals.append("offline cache artifacts failed hash verification for: " + ", ".join(verification["corrupt"]))
        if verification["wrong_architecture"]:
            refusals.append("offline cache artifacts target the wrong architecture for: " + ", ".join(verification["wrong_architecture"]))
        if verification["architecture_unproven"]:
            refusals.append("offline cache artifacts have unproven architecture for: " + ", ".join(verification["architecture_unproven"]))
        plan["dedup"] = {
            "unique_artifact_hashes": verification["unique_artifact_hashes"],
            "duplicate_artifacts": verification["duplicate_artifacts"],
        }
    elif root is None and composed_map:
        refusals.append("offline cache is not available; install requires a verified local cache")

    managed_verification: dict[str, Any] | None = None
    extension_table = (validated or {}).get("by_package") or {}
    if validated is not None and managed_map and snapshot_ok:
        pins = extension_versions if extension_versions is not None else load_extension_versions(
            root or DEFAULT_CACHE, extension_table,
            path=(root / EXTENSION_VERSIONS_FILENAME if root else None))
        for package, (pack, version) in sorted(managed_map.items()):
            if pins.get((pack, package)) != version:
                refusals.append(f"managed pin table disagrees for {pack}/{package}")
        if root is None:
            refusals.append("managed selection needs a verified local cache; none is available")
        else:
            managed_verification = _verify_managed_closure(
                composed=managed_map, identities=extension_table, cache_root=root,
                suite=validated["suite"], host_architecture=host_architecture)
            if managed_verification["incomplete"]:
                refusals.append("managed cache is incomplete for: "
                                + ", ".join(managed_verification["incomplete"]))
            if managed_verification["corrupt"]:
                refusals.append("managed artifacts failed hash verification for: "
                                + ", ".join(managed_verification["corrupt"]))
            if managed_verification["wrong_architecture"]:
                refusals.append("managed artifacts target the wrong architecture for: "
                                + ", ".join(managed_verification["wrong_architecture"]))
            if managed_verification["index_mismatch"]:
                refusals.append("managed repository index disagrees with the pins for: "
                                + ", ".join(managed_verification["index_mismatch"]))
            seam = _managed_seam_findings(repository=validated["repository"],
                                            cache_root=root)
            seam.extend(_managed_signature_findings(root=root, suite=validated["suite"],
                                                     repository=validated["repository"]))
            refusals.extend(seam)

    # A selected application that has no verified install closure blocks the whole
    # composition: installing only the Debian subset while unhandled rows remain would
    # be a silent partial success. reference-only and download-only rows stay distinct
    # (they are deliberately outside the install scope and name their own owner/route).
    unresolved_required = sorted(
        {item["id"] for item in resolution["debian"]["build_prerequisite"]}
        | {item["id"] for item in resolution["sources"]["verification_required"]})
    unresolved = unresolved_required + sorted(
        {item["id"] for item in resolution["sources"]["reference_only"]}
        | {item["id"] for item in resolution["sources"]["download_only"]})
    # Compatibility flags and disclosure cannot authorize silently omitting a required
    # application. The flag remains accepted for older callers, but only rows already
    # classified outside the install scope can accompany an installable partial plan.
    if unresolved_required:
        refusals.append(
            "no verified install closure for: " + ", ".join(unresolved_required)
            + "; this selection is not installed while those applications remain "
              "unhandled")
    plan["unresolved_required"] = unresolved_required
    plan["all_or_nothing"] = True
    plan["refusals"] = refusals
    plan["verification"] = verification
    plan["managed"]["verification"] = managed_verification
    plan["unresolved_selection"] = unresolved
    plan["partial"] = bool(unresolved)
    plan["delivery"] = {
        "offline_verified_packages": sorted(set(composed_map) | set(managed_map)),
        "offline_debian_packages": sorted(composed_map),
        "managed_debian_packages": sorted(managed_map),
        "optional_online_signed": [
            {"id": item["id"], "declared_bytes": item.get("declared_bytes"),
             "requires_network": True, "consent_required": True}
            for item in resolution["sources"].get("optional_online_signed", [])],
    }
    plan["offline"] = True
    plan["read_only"] = True
    plan["consent_required"] = True
    plan["install_allowed"] = not refusals and bool(composed_map or managed_map)
    return plan


def _validated_extensions(extensions: dict[str, Any] | None, catalog: dict[str, Any],
                         lock: dict[str, Any], cache_root: str | Path | None,
                         host_architecture: str | None, *,
                         target_root: str | os.PathLike | None = None) -> dict[str, Any] | None:
    """Normalize the caller's extension input into one validated table, or ``None``.

    A path, a raw manifest dict or an already-validated table are all accepted, and all
    three go through the same catalog/lock/index cross-check; nothing is trusted because
    it arrived with a friendly flag.
    """
    if extensions is None:
        return None
    sources = _import_app_pack_sources()
    if isinstance(extensions, (str, os.PathLike)):
        manifest = sources.load_extension_manifest(extensions)
    elif isinstance(extensions, dict) and "by_package" in extensions and "by_app" in extensions:
        # A public in-process dict is data, not proof of validation or installation.
        manifest = {"schema": sources.EXTENSION_MANIFEST_SCHEMA,
                    "suite": extensions.get("suite"), "architecture": extensions.get("architecture"),
                    "repository": extensions.get("repository"), "packages": extensions.get("records")}
    elif isinstance(extensions, dict):
        manifest = extensions
    else:
        raise ValueError("extension input must be a manifest path, manifest or validated table")
    return sources.validate_extension_manifest(
        manifest, catalog, lock, host_architecture=host_architecture,
        target_root='/' if target_root is None else target_root)


def install_composition(
    kind: str,
    ident: str,
    *,
    catalog: dict[str, Any] | None = None,
    lock: dict[str, Any] | None = None,
    cache_root: str | Path = DEFAULT_CACHE,
    runner: Callable[..., Any] = subprocess.run,
    versions: dict[tuple[str, str], str] | None = None,
    host_architecture: str | None = None,
    selections: dict[str, Any] | None = None,
    target_root: str | os.PathLike | None = None,
    role: Any = None,
    desktop_default_status: dict[str, Any] | None = None,
    user_confirmed: bool = False,
    extensions: dict[str, Any] | None = None,
    extension_versions: dict[tuple[str, str], str] | None = None,
    require_complete: bool = False,
    allow_partial_disclosed: bool = False,
) -> Any:
    """Install a composed selection only after its whole closure verifies.

    Confirmation is not a licence to skip applications: a selection whose required rows
    have no verified install closure raises before any effect, for every layer.
    The legacy ``allow_partial_disclosed`` and ``require_complete`` parameters never
    permit omission of required rows. Partial disclosure can cover only reference-only
    and download-only identities already outside this installation's scope; it cannot
    bypass completeness, closure, hash, architecture, pin, index or authentication.
    

    This is the composed sibling of :func:`install_pack`. It refuses before any
    effect when the plan is refused (source trust / pin / closure / architecture)
    or when the caller has not confirmed, then installs each contributing pack's
    pinned offline selection under one SEC01 service-policy guard so the deny
    policy covers the entire transaction. No update, no network, no autoremove.
    """
    if user_confirmed is not True:
        raise ValueError("composed installation requires explicit user confirmation before any effect")
    plan = plan_composition(
        kind, ident, catalog=catalog, lock=lock, cache_root=cache_root,
        selections=selections, host_architecture=host_architecture, versions=versions,
        extensions=extensions, extension_versions=extension_versions, target_root=target_root,
        require_complete=require_complete or not allow_partial_disclosed)
    if require_complete and plan["partial"]:
        raise ValueError("refused before effects; this selection still has unresolved "
                         "applications: " + ", ".join(plan["unresolved_selection"]))
    if not plan["install_allowed"]:
        detail = ("; ".join(plan["refusals"]) if plan["refusals"]
                  else "nothing in this selection is installable offline")
        raise FileNotFoundError("refused before effects; composed closure is not verified: " + detail)

    root = _cache_root(cache_root)
    env = {
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "DEBIAN_FRONTEND": "noninteractive",
        "SYSTEMD_OFFLINE": "1",
    }
    package_state_before_apt = (
        desktop_service_policy.installed_package_state(target_root)
        if target_root is not None else None
    )
    if _is_default_cache(root):
        rc_offline.check(set(plan["contributing_packs"]),
                         managed=bool(plan["managed"]["tokens_by_pack"]))
    last_result = None
    with _service_policy_guard() as policy_token:
        if policy_token is not None:
            env[_SERVICE_POLICY_ENV] = policy_token
        for pack in plan["contributing_packs"]:
            tokens = plan["debian"]["tokens_by_pack"][pack]
            archive_dir = root / pack
            command = [
                "apt-get", "--no-download", "--no-remove", "--yes", "--no-install-recommends",
                "-o", f"Dir::Cache::archives={archive_dir}/", "install", *tokens,
            ]
            if _is_default_cache(root):
                command = rc_offline.command(archive_dir, tokens)
            last_result = runner(command, check=True, text=True, env=env)
        managed_tokens = sorted({token
                                  for tokens in plan["managed"]["tokens_by_pack"].values()
                                  for token in tokens})
        if managed_tokens:
            # The managed closure installs through the same authenticated seam, after the
            # frozen selections so its declared Debian dependencies are already present.
            managed_command = managed_apt_command(cache_root=root, tokens=managed_tokens)
            last_result = runner(managed_command, check=True, text=True, env=env)
        status = desktop_service_policy.apply_post_apt_desktop_default(
            target_root, role=role, package_state_before_apt=package_state_before_apt,
            service_policy_in_force=_service_policy_transaction_in_force())
        if desktop_default_status is not None:
            desktop_default_status.update(status)
    return {"results": last_result, "plan": {k: plan[k] for k in
                ("contributing_packs", "installable_offline", "applications", "dependencies",
                 "unresolved_selection", "partial", "delivery")},
            "managed_packages": plan["managed"]["packages"],
            "managed_tokens_by_pack": plan["managed"]["tokens_by_pack"]}


def plan_catalog(catalog: dict[str, Any] | None) -> dict[str, Any]:
    return catalog if catalog is not None else load_catalog()


# ===========================================================================
# Managed-debian extensions: the connected route from a resolved selection to the
# normal authenticated installer.
#
# A staged ``.deb`` alone is not installable: APT needs ``Packages``/``Release``
# metadata plus a signature. The build stage (``os_image/app_artifact_packages.py``)
# emits both into the caller-owned cache and hands the package/build owner an exact
# signing contract. At plan time this layer re-reads only *installed* data - the
# catalog, the source lock, the extension manifest, the additive pin table, the
# shipped index and the staged artifacts - and refuses before any effect on the
# smallest mismatch. Authentication is never relaxed: there is no ``trusted=yes``,
# no ``AllowUnauthenticated``, no caller-supplied URL, path, package list or command.
# ===========================================================================


def load_extension_manifest(cache_root: str | Path = DEFAULT_CACHE,
                           path: str | os.PathLike | None = None) -> dict[str, Any] | None:
    """Read the extension manifest beside the cache (absent means: no extensions)."""
    sources = _import_app_pack_sources()
    target = Path(path) if path is not None else Path(cache_root) / EXTENSIONS_FILENAME
    if not target.is_file():
        return None
    return sources.load_extension_manifest(target)


def load_extension_versions(
    cache_root: str | Path = DEFAULT_CACHE,
    identities: dict[str, dict[str, Any]] | None = None,
    *,
    path: str | os.PathLike | None = None,
) -> dict[tuple[str, str], str]:
    """Load and validate the additive managed pin table.

    Mirrors :func:`load_frozen_versions` discipline (strict UTF-8, canonical LF, exact
    header, three columns, valid tokens, no duplicates) and then requires an *exact*
    key and version match against the validated extension records. An extra row naming
    any other package - even a plausible one - is a refusal, so an untrusted TSV can
    never enlarge the installable set.
    """
    root = Path(cache_root)
    target = Path(path) if path is not None else root / EXTENSION_VERSIONS_FILENAME
    try:
        raw = target.read_bytes()
    except FileNotFoundError:
        raise FileNotFoundError(f"managed pin table is missing from the cache: {target}") from None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("managed pin table must be UTF-8") from exc
    if "\r" in text or not text.endswith("\n"):
        raise ValueError("managed pin table must use canonical LF lines")
    lines = text.splitlines()
    if not lines or lines[0] != EXTENSION_VERSIONS_HEADER:
        raise ValueError("managed pin table header mismatch")
    versions: dict[tuple[str, str], str] = {}
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) != 3:
            raise ValueError("malformed managed pin table row")
        pack, package, version = parts
        if not _PACKAGE.fullmatch(package) or not _VERSION_TOKEN.fullmatch(version):
            raise ValueError(f"invalid package or version token: {package}={version}")
        key = (pack, package)
        if key in versions:
            raise ValueError(f"duplicate managed pin row: {pack}\t{package}")
        versions[key] = version
    expected = {(record["pack"], record["package"]): record["version"]
                for record in (identities or {}).values()}
    if set(versions) != set(expected):
        extra = sorted({f"{pack}/{package}" for (pack, package) in set(versions) - set(expected)})
        missing = sorted({f"{pack}/{package}" for (pack, package) in set(expected) - set(versions)})
        raise ValueError("managed pin table rows differ from the validated extensions; "
                         "unknown row(s): " + ", ".join(extra) +
                         "; unpinned row(s): " + ", ".join(missing))
    for key, version in versions.items():
        if expected[key] != version:
            raise ValueError(f"managed pin {key[1]}={version} differs from the extension record "
                             f"{expected[key]}")
    return versions


def read_packages_index(path: str | Path) -> list[dict[str, str]]:
    """Parse a Debian ``Packages`` index into stanzas (plain text only)."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    stanzas: list[dict[str, str]] = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        fields: dict[str, str] = {}
        for line in block.splitlines():
            if line.startswith((" ", "\t")):
                continue
            name, _, value = line.partition(":")
            key = name.strip()
            fields[key] = value.strip()
        if fields:
            stanzas.append(fields)
    return stanzas


def _managed_seam_findings(*, repository: dict[str, Any],
                          cache_root: Path | None = None) -> list[str]:
    """Verify the installed repository seam without touching or configuring APT."""
    findings: list[str] = []
    cache_root_path = Path(cache_root) if cache_root is not None else Path("/")
    stanza_sha = (repository.get("sources_stanza") or {}).get("text_sha256")
    keyring_sha = repository.get("keyring_sha256")
    targets = (("repository sources stanza", Path(MANAGED_SOURCES_STANZA_PATH), stanza_sha),)
    if keyring_sha:
        targets = targets + (("repository keyring", Path(MANAGED_KEYRING_PATH),
                               keyring_sha),)
    else:
        findings.append("the signing keyring digest is not recorded in the extension manifest")
    for index in repository.get("indices", []):
        path = cache_root_path / str(index.get("path", ""))
        if path.is_symlink() or not path.is_file():
            findings.append(f"the managed repository index {index.get('path')} is missing")
            continue
        if _file_sha256(path) != index.get("sha256"):
            findings.append(f"the managed repository index {index.get('path')} differs from "
                             "the manifest digest")
    for label, path, expected in targets:
        try:
            found = path.lstat()
        except OSError:
            findings.append(f"{label} is not installed at {path}")
            continue
        if stat.S_ISLNK(found.st_mode) or not stat.S_ISREG(found.st_mode):
            findings.append(f"{label} must be a regular non-symlink file")
            continue
        if _stat_uid(found) != _ROOT_UID:
            findings.append(f"{label} is not root-owned")
            continue
        if _stat_mode(found) & 0o022:
            findings.append(f"{label} is group/world writable")
            continue
        try:
            _opened, body = _read_open_file(path, found)
        except ServicePolicyError as exc:
            findings.append(f"{label} could not be read safely: {exc}")
            continue
        if expected is not None and hashlib.sha256(body).hexdigest() != expected:
            findings.append(f"{label} differs from the manifest digest")
        lowered = body.decode("utf-8", "replace").lower()
        for marker in _FORBIDDEN_APT_MARKERS:
            if marker in lowered:
                findings.append(f"{label} weakens APT authentication: {marker}")
        if label.endswith("sources stanza") and "signed-by:" not in lowered:
            findings.append("the sources stanza pins no signing key (Signed-By is missing)")
    return findings


def _managed_signature_findings(*, root: Path | None, suite: str,
                                repository: dict[str, Any]) -> list[str]:
    """Verify the signed Release and its index pins before asking for consent."""
    findings: list[str] = []
    if root is None:
        return findings
    if repository.get("release_unsigned") is not False:
        return findings + ["the managed repository index is unsigned; authentication cannot be "
                           "satisfied by disabling authentication"]
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}',suite):
        return findings + ["the managed repository suite is invalid"]
    release_dir = root / REPOSITORY_SUBDIR / suite
    body = release_dir / "Release"
    signed = release_dir / "InRelease"
    if not body.is_file() or body.is_symlink():
        return findings + ["the managed repository Release file is missing"]
    if not signed.is_file() or signed.is_symlink():
        return findings + ["the managed repository declares a signed index but InRelease is "
                           "missing"]
    try:
        if body.stat().st_size > 4*1024*1024 or signed.stat().st_size > 8*1024*1024:
            raise ValueError('oversized metadata')
        release = body.read_bytes()
        spec = repository.get('release')
        if (not isinstance(spec,dict) or spec.get('path') != f'dists/{suite}/Release'
                or spec.get('bytes') != len(release)
                or spec.get('sha256') != hashlib.sha256(release).hexdigest()):
            raise ValueError('Release pin mismatch')
        ring = Path(MANAGED_KEYRING_PATH)
        info = ring.lstat()
        if (not stat.S_ISREG(info.st_mode) or _stat_uid(info) != _ROOT_UID or _stat_mode(info) & 0o022
                or ring.is_symlink() or repository.get('keyring_sha256') != MANAGED_KEYRING_SHA256
                or _file_sha256(ring) != MANAGED_KEYRING_SHA256):
            raise ValueError('untrusted keyring')
        verified = subprocess.run(['/usr/bin/gpgv','--keyring',str(ring),'--status-fd','2',
                                   '--output','-','--',str(signed)], capture_output=True, timeout=15,
                                  env={'PATH':'/usr/bin:/bin','LC_ALL':'C'}, check=False)
        valid = [line.split()[2] for line in verified.stderr.splitlines()
                 if line.startswith(b'[GNUPG:] VALIDSIG ') and len(line.split())>2]
        if (verified.returncode != 0 or valid != [MANAGED_SIGNER.encode()]
                or verified.stdout not in (release,release+b'\n')):
            raise ValueError('signature verification failed')
        signed_indices = {}
        lines = release.decode('utf-8').splitlines()
        if lines.count('SHA256:') != 1:
            raise ValueError('missing or duplicate SHA256 section')
        for line in lines[lines.index('SHA256:')+1:]:
            if not line.strip() or not line.startswith((' ', '\t')):
                break
            fields=line.split()
            if (len(fields)!=3 or not re.fullmatch(r'[a-f0-9]{64}',fields[0])
                    or not fields[1].isdigit() or fields[2] in signed_indices):
                raise ValueError('invalid signed index')
            signed_indices[fields[2]]=(fields[0],int(fields[1]))
        indices = repository.get('indices')
        if not isinstance(indices,list) or not indices:
            raise ValueError('missing index pins')
        prefix=f'dists/{suite}/'
        seen=set()
        for index in indices:
            if not isinstance(index,dict) or not isinstance(index.get('path'),str):
                raise ValueError('invalid index pin')
            path=index['path']
            if (type(index.get('bytes')) is not int or index['bytes'] < 0
                    or not path.startswith(prefix) or path in seen or '..' in Path(path).parts
                    or signed_indices.get(path[len(prefix):]) != (index.get('sha256'),index.get('bytes'))):
                raise ValueError('signed index pin mismatch')
            seen.add(path)
        if {path[len(prefix):] for path in seen} != set(signed_indices):
            raise ValueError('signed index coverage mismatch')
    except (OSError,ValueError,TypeError,KeyError,UnicodeError,subprocess.SubprocessError):
        findings.append("the managed repository signature or signed metadata could not be verified")
    return findings


def _clearsigned_payload_matches(signed_text: str, release_text: str) -> bool:
    """The same clearsign payload rule the build stage applies (kept byte-consistent)."""
    if signed_text.rstrip("\n") == release_text.rstrip("\n"):
        return True
    unescaped = "\n".join(line[2:] if line.startswith("- -") else line
                           for line in signed_text.splitlines())
    return unescaped.rstrip("\n") == release_text.rstrip("\n")


def _verify_managed_closure(*, composed: dict[str, tuple[str, str]],
                           identities: dict[str, dict[str, Any]],
                           cache_root: Path, suite: str,
                           host_architecture: str | None) -> dict[str, Any]:
    """Hash, architecture and index-pin verification of every managed artifact."""
    incomplete: list[str] = []
    corrupt: list[str] = []
    wrong_arch: list[str] = []
    index_mismatch: list[str] = []
    verified: list[str] = []
    index_cache: dict[str, list[dict[str, str]]] = {}
    for package in sorted(composed):
        pack, version = composed[package]
        record = identities.get(package)
        if record is None:
            raise ValueError(f"managed package {package} has no validated extension record")
        if record["version"] != version:
            raise ValueError(f"managed pin for {package} drifted from its extension record")
        path = cache_root / pack / record["filename"]
        if path.is_symlink() or not path.is_file():
            incomplete.append(package)
            continue
        actual = _file_sha256(path)
        if actual != record["sha256"]:
            corrupt.append(package)
            continue
        arch = record["architecture"]
        if host_architecture is not None and arch != "all" and arch != host_architecture:
            wrong_arch.append(package)
            continue
        index_path = cache_root / REPOSITORY_SUBDIR / suite / pack / f"binary-{arch}" / "Packages"
        key = str(index_path)
        if key not in index_cache:
            index_cache[key] = read_packages_index(index_path) if index_path.is_file() else []
        stanzas = index_cache[key]
        match = next((stanza for stanza in stanzas
                       if stanza.get("Package") == package), None)
        if match is None:
            index_mismatch.append(f"{package} (no index entry)")
            continue
        for field, expected in (("Version", record["version"]),
                                 ("Architecture", arch),
                                 ("SHA256", record["sha256"]),
                                 ("Size", str(record["bytes"])),
                                 ("Filename", f"{pack}/{record['filename']}")):
            if match.get(field) != expected:
                index_mismatch.append(f"{package} index {field} differs from the pin")
                break
        else:
            depends = match.get("Depends", "")
            rendered = ", ".join(record["dependency_pins"] if record.get("source_kind") == "python-plan"
                                 else record["depends"])
            if depends != rendered:
                index_mismatch.append(f"{package} index Depends differs from the pin")
            else:
                verified.append(package)
    return {"verified": verified, "incomplete": incomplete, "corrupt": corrupt,
            "wrong_architecture": wrong_arch, "index_mismatch": index_mismatch}


def managed_apt_command(*, cache_root: Path, tokens: list[str]) -> list[str]:
    """The one fixed argv shape a managed selection may produce.

    Identical discipline to the frozen pack install: no download, no recommends,
    exact ``name=version`` tokens, and only the caller-owned archive directory. No
    option is ever taken from a caller, and nothing here adds an apt source, key or
    configuration - that is the build owner's separate, signed step.
    """
    if not tokens or not all(re.fullmatch(r'[a-z0-9][a-z0-9+.-]*=[0-9][A-Za-z0-9.+:~-]*',t)
                             for t in tokens):
        raise ValueError("An exact package version is required")
    root = _cache_root(cache_root)
    command = ["apt-get", "--no-download", "--no-remove", "--yes", "--no-install-recommends",
               "-o", f"Dir::Cache::archives={root / 'development'}/", "install", *tokens]
    if _is_default_cache(root):
        command = rc_offline.command(root / "development", tokens)
    joined = " ".join(command).lower()
    for marker in _FORBIDDEN_APT_MARKERS:
        if marker in joined:
            raise ValueError("managed installation may not weaken APT authentication: " + marker)
    return command

