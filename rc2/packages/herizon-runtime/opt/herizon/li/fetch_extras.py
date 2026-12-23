"""User-initiated verified pulls of FETCH-tier extras (system paths only).

Offline by default: loading the manifest and planning a pull never touch the
network. A pull starts only with explicit user confirmation, shows the
entry's license and size first, then downloads to system staging, verifies
the sha256 (plus the vendor's release checksum file where one is published)
BEFORE any install, refuses an upstream deb whose declared Architecture this
host cannot install before any install command is handed back, inspects a
tarball's member and link targets against its pinned install prefix before
any /bin/tar command is handed back (headers only: nothing is extracted or
executed, each decompressed header, metadata record and declared payload
byte is charged against a bounded inspection budget before it is allocated
so oversized PAX or GNU metadata is refused instead of parsed, repeated or
contradictory metadata is resolved the way GNU tar resolves it or refused as
ambiguous, the xz decoder is held to a memory ceiling liblzma applies before
it allocates, and the compressed container is read to its own end so a
damaged trailer cannot pass), installs to system prefixes only, and records
the install. A damaged
installed-version record is never guessed past or overwritten. Apt
sources are never added without the entry's review note; curl|sh, dotfiles,
$HOME and persistence targets are always refused.
"""

from __future__ import annotations

import bz2
import gzip
import hashlib
import io
import json
import lzma
import posixpath
import os
import stat
import secrets
import re
import subprocess
import tarfile
import zlib
from pathlib import Path
from typing import Any, Callable, NoReturn
from urllib import request as _urllib_request
from urllib.error import URLError
from urllib.parse import urlsplit, unquote

MANIFEST_PATH = Path(__file__).resolve().parent / "fetch_manifest.json"
SCHEMA_VERSION = 1
SYSTEM_PREFIXES = ("/usr/local", "/opt")
STAGING_DIR = Path("/var/cache/herizon/fetches")
STATE_PATH = Path("/var/lib/herizon/fetches.json")
KINDS = ("deb-upstream", "tarball-bin", "apt-repo")
ACCOUNTS = ("none", "optional", "required")
TELEMETRY = ("none", "opt-out", "switch")
UPDATE_PATHS = ("repo-inherited", "upstream-rss-manual", "none-flagged")
LICENSE_FETCH_CAP = 2 * 1024 * 1024
SIGNATURE_FETCH_CAP = 1024 * 1024
DPKG_PATH = "/usr/bin/dpkg"
DPKG_DEB_PATH = "/usr/bin/dpkg-deb"
DEB_ARCH_ALL = "all"
ARCH_METADATA_TIMEOUT = 30
# Archive inspection ceilings. They bound the work a downloaded tarball can force
# (stream bytes touched, members parsed, bytes declared to expand, metadata records
# allocated, path metadata) while the shipped tarball-bin entries stay well inside them.
ARCHIVE_MAX_RAW_BYTES = 1024 * 1024 * 1024
ARCHIVE_MAX_EXPANDED_BYTES = 2 * 1024 * 1024 * 1024
ARCHIVE_MAX_MEMBERS = 32768
ARCHIVE_MAX_NAME_BYTES = 4096
# Metadata ceilings. A PAX extended/global header or a GNU long-name/long-link header is a
# record the inspector must read before it can see the member it describes, so its length is
# charged from the header block alone, before any of its bytes are allocated. One record may
# never exceed ARCHIVE_MAX_ENTRY_METADATA_BYTES (16x the path ceiling above, which is what a
# record can legitimately carry), a member may never sit behind more than
# ARCHIVE_MAX_METADATA_PER_MEMBER chained records, and metadata in total may not take more
# than 1/32 of the expansion budget. Peak allocation therefore stays at one bounded record,
# never at whatever a compressed archive claims.
ARCHIVE_MAX_ENTRY_METADATA_BYTES = 64 * 1024
ARCHIVE_MAX_METADATA_PER_MEMBER = 8
ARCHIVE_MAX_METADATA_BYTES = ARCHIVE_MAX_EXPANDED_BYTES // 32
# One PAX header carries a handful of fields in practice; this bounds the parse work inside
# an already size-bounded record instead of trusting a record to stay small.
ARCHIVE_MAX_PAX_FIELDS = 512
ARCHIVE_SKIP_CHUNK = 64 * 1024
# An xz decoder allocates the whole dictionary its stream header names before it produces a
# single byte, and that header is 12-28 bytes long: the decompressed-size ceilings above can
# therefore never bound it. lzma.LZMAFile passes no memory limit at all, so a 168-byte .xz
# header naming a 4 GiB dictionary asked libc for 4 GiB (observed as a leaked MemoryError).
# liblzma's memlimit is checked while the block header is parsed, i.e. before the allocation,
# and it is what this guard uses: 128 MiB covers the largest dictionary a release tarball is
# built with (xz -9e names 64 MiB) and stays a quarter of this process's own ceiling.
ARCHIVE_MAX_XZ_DECODER_MEMORY_BYTES = 128 * 1024 * 1024
ARCHIVE_XZ_INPUT_CHUNK = 64 * 1024
# XZ file format 2.2: streams may be separated, or a file end padded, by null bytes, and a
# concatenated-stream decoder must accept any such run whose length is a multiple of four.
# Only the run's length modulo this alignment is ever kept, so padding is validated without
# buffering it.
ARCHIVE_XZ_PADDING_ALIGNMENT = 4
# Keywords whose value decides where a member is written or how far the walk must advance.
# GNU tar (1.35, the reader the install argv uses) resolves a keyword that is repeated in
# separate records by the last record of a scope, lets a member's own extended record beat
# any global record whatever their order, and lets a PAX path beat a GNU long-name record.
# Inside one single record it is not consistent: a global record resolves to its first
# value while an extended record resolves to its last one. Repeats of these keywords inside
# one record are therefore refused as ambiguous rather than guessed at.
ARCHIVE_DECISIVE_PAX_KEYS = frozenset({"path", "linkpath", "size"})
ARCHIVE_MEMBER_TYPES = (tarfile.REGTYPE, tarfile.DIRTYPE, tarfile.SYMTYPE, tarfile.LNKTYPE)
ARCHIVE_PAX_EXTENDED_TYPES = (tarfile.XHDTYPE, tarfile.SOLARIS_XHDTYPE)
ARCHIVE_PAX_GLOBAL_TYPE = tarfile.XGLTYPE
ARCHIVE_GNU_LONGNAME_TYPE = tarfile.GNUTYPE_LONGNAME
ARCHIVE_GNU_LONGLINK_TYPE = tarfile.GNUTYPE_LONGLINK
ARCHIVE_METADATA_TYPES = ARCHIVE_PAX_EXTENDED_TYPES + (
    ARCHIVE_PAX_GLOBAL_TYPE, ARCHIVE_GNU_LONGNAME_TYPE, ARCHIVE_GNU_LONGLINK_TYPE)
ARCHIVE_METADATA_LABELS = {
    tarfile.XHDTYPE: "PAX extended header",
    tarfile.SOLARIS_XHDTYPE: "Solaris extended header",
    tarfile.XGLTYPE: "PAX global header",
    tarfile.GNUTYPE_LONGNAME: "GNU long-name header",
    tarfile.GNUTYPE_LONGLINK: "GNU long-link header",
}
# A sparse entry's payload is not laid out the way the guard frames regular data, and the
# fixed install argv would not restore it faithfully; those headers are refused, not guessed.
ARCHIVE_SPARSE_KEYS = frozenset({
    "GNU.sparse.map", "GNU.sparse.name", "GNU.sparse.offset", "GNU.sparse.numbytes",
    "GNU.sparse.size", "GNU.sparse.realsize", "GNU.sparse.major", "GNU.sparse.minor",
})
# tarfile's own reading defaults, so header decoding matches what `tar` would install.
ARCHIVE_ENCODING = "utf-8"
ARCHIVE_ERRORS = "surrogateescape"
# A damaged container, header or decompressed stream is always a malformed archive: nothing
# here is allowed to reach the caller as an unhandled crash. zlib.error and LZMAError are
# what gzip and xz raise when the bytes stop making sense partway through.
ARCHIVE_STREAM_ERRORS = (tarfile.TarError, OSError, EOFError, ValueError,
                         zlib.error, lzma.LZMAError)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+~:-]*$")
_NAME = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")
# Debian architecture ids are lowercase alphanumeric tokens joined by single
# hyphens (hurd-i386, kfreebsd-amd64); a host must not reject its own native arch.
_ARCHITECTURE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_USER_SCOPE_PREFIXES = ("/home", "/root")
_PERSIST_PREFIXES = ("/mnt", "/media", "/persist")
_HINT_FORBIDDEN = ("$HOME", "${HOME}", "~", "/home/", "/root/", "dotfile", "curl", "wget")
_SHELL_PIPE = re.compile(r"\|\s*(sh|bash|dash|zsh)\b")
_ARCHIVE_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_ARCHIVE_UNSAFE_CHARS = ("\x00", "\n", "\r")
# A PAX record is "<length> <keyword>=<value>\n", the length covering the whole record.
_PAX_RECORD_PREFIX = re.compile(rb"\s*([0-9]{1,12})\s")
# Container magics, taken from the staged bytes; the file name is never trusted.
_ARCHIVE_GZIP_MAGIC = b"\x1f\x8b"
_ARCHIVE_BZIP2_MAGIC = b"BZh"
_ARCHIVE_XZ_MAGIC = b"\xfd7zXZ\x00"
_ARCHIVE_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"

# Injectable metadata runner: takes an argv list, returns (returncode, stdout).
ArchitectureRun = Callable[[list[str]], tuple[int, str]]


class FetchRefusal(ValueError):
    """A named honest refusal of a fetch-manifest pull."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def _https(value: Any) -> str:
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        raise FetchRefusal("insecure-url", "Fetch entries need an absolute credential-free HTTPS URL.")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.fragment or parsed.port == 0):
            raise ValueError("unsafe HTTPS URL")
    except ValueError as exc:
        raise FetchRefusal("insecure-url", "Fetch entries need an absolute credential-free HTTPS URL.") from exc
    return value


class _HTTPSOnlyRedirect(_urllib_request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _hint_is_clean(hint: Any) -> str:
    if not isinstance(hint, str) or not hint.strip():
        raise FetchRefusal("invalid-manifest", "Fetch entry needs an install hint.")
    lowered = hint.lower()
    if any(marker.lower() in lowered for marker in _HINT_FORBIDDEN):
        raise FetchRefusal("user-scope-target", "Install hint must not touch user scope or use curl/wget.")
    if _SHELL_PIPE.search(hint):
        raise FetchRefusal("user-scope-target", "Install hint must never pipe into a shell.")
    return hint


def _in_system_prefix(path: str) -> bool:
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in SYSTEM_PREFIXES)


def _in_user_scope(path: str) -> bool:
    if any(marker in path for marker in ("$HOME", "${HOME}")) or path.startswith("~"):
        return True
    return any(path == p or path.startswith(p.rstrip("/") + "/")
               for p in _USER_SCOPE_PREFIXES + _PERSIST_PREFIXES)


def validate_entry(raw: Any) -> dict[str, Any]:
    """Validate one manifest entry structurally (a null sha256 stays pull-blocked)."""
    if not isinstance(raw, dict):
        raise FetchRefusal("invalid-manifest", "Fetch entry must be an object.")
    name = raw.get("name")
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise FetchRefusal("invalid-manifest", "Fetch entry needs a valid package name.")
    version = raw.get("version")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise FetchRefusal("invalid-manifest", f"Fetch entry {name} needs a pinned version.")
    if raw.get("tier") != "fetch":
        raise FetchRefusal("invalid-manifest", f"Fetch entry {name} must be tier fetch.")
    if not isinstance(raw.get("license"), str) or not raw["license"].strip():
        raise FetchRefusal("invalid-manifest", f"Fetch entry {name} must name its license.")
    license_url = _https(raw.get("license_url"))
    kind = raw.get("kind")
    if kind not in KINDS:
        raise FetchRefusal("invalid-manifest", f"Fetch entry {name} has an unknown kind.")
    url = _https(raw.get("url"))
    sha256 = raw.get("sha256")
    if sha256 is not None:
        if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256.lower()):
            raise FetchRefusal("invalid-manifest", f"Fetch entry {name} has a malformed sha256.")
        sha256 = sha256.lower()
    size = raw.get("size_bytes")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise FetchRefusal("invalid-manifest", f"Fetch entry {name} needs a positive size_bytes.")
    hint = _hint_is_clean(raw.get("install_hint"))
    if raw.get("accounts") not in ACCOUNTS:
        raise FetchRefusal("invalid-manifest", f"Fetch entry {name} needs accounts none|optional|required.")
    if raw.get("telemetry") not in TELEMETRY:
        raise FetchRefusal("invalid-manifest", f"Fetch entry {name} needs telemetry none|opt-out|switch.")
    if raw.get("update_path") not in UPDATE_PATHS:
        raise FetchRefusal("invalid-manifest", f"Fetch entry {name} needs a known update_path.")
    review_note = raw.get("review_note")
    if kind == "apt-repo":
        if not isinstance(review_note, str) or not review_note.strip():
            raise FetchRefusal(
                "apt-repo-needs-review-note",
                f"Fetch entry {name} must not add an apt source without its review note.",
            )
    signature_url = raw.get("signature_url")
    signature_sha256 = raw.get("signature_sha256")
    if signature_url is not None or signature_sha256 is not None:
        signature_url = _https(signature_url)
        if not isinstance(signature_sha256, str) or not _SHA256.fullmatch(signature_sha256.lower()):
            raise FetchRefusal(
                "invalid-manifest",
                f"Fetch entry {name} must pin the release checksum file hash with its URL.",
            )
        signature_sha256 = signature_sha256.lower()
    prefix = raw.get("install_prefix")
    if prefix is not None:
        if not isinstance(prefix, str) or not _in_system_prefix(prefix) or _in_user_scope(prefix):
            raise FetchRefusal("outside-system-prefix", f"Fetch entry {name} must install under /usr/local or /opt.")
    elif kind == "tarball-bin":
        raise FetchRefusal("outside-system-prefix", f"Fetch entry {name} must pin an install_prefix under /usr/local or /opt.")
    entry = dict(raw)
    entry.update({
        "license_url": license_url, "url": url, "sha256": sha256,
        "install_hint": hint, "signature_url": signature_url,
        "signature_sha256": signature_sha256, "install_prefix": prefix,
    })
    return entry


def load_manifest(path: str | Path = MANIFEST_PATH, *, sources_lock=None) -> dict[str, Any]:
    """Load and structurally validate the fetch manifest (no network)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FetchRefusal("invalid-manifest", "Fetch manifest is missing.") from None
    except (ValueError, UnicodeDecodeError) as exc:
        raise FetchRefusal("invalid-manifest", "Fetch manifest is not valid JSON.") from exc
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise FetchRefusal("invalid-manifest", "Fetch manifest has an unsupported schema.")
    raw_entries = data.get("entries")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise FetchRefusal("invalid-manifest", "Fetch manifest has no entries.")
    entries: dict[str, dict[str, Any]] = {}
    for raw in raw_entries:
        if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
            raise FetchRefusal("invalid-manifest", "Fetch entry needs a valid identity.")
        if raw["name"] in entries:
            raise FetchRefusal("invalid-manifest", f"Duplicate fetch entry: {raw['name']}.")
        entries[raw["name"]] = dict(raw)
    bindings = data.get("canonical_bindings", {})
    if not isinstance(bindings, dict):
        raise FetchRefusal("invalid-manifest", "Canonical source bindings must be an object.")
    if bindings:
        from li.app_pack_sources import load_sources_lock, AppPackSourcesError
        try:
            lock = load_sources_lock() if sources_lock is None else sources_lock
        except AppPackSourcesError as exc:
            raise FetchRefusal("canonical-source-unavailable", "The maintained App Packs source lock is unavailable.") from exc
        for name, binding in bindings.items():
            if name not in entries or not isinstance(binding, dict) or binding.get("source_id") != name:
                raise FetchRefusal("invalid-manifest", "Canonical bindings must preserve the same app identity.")
            records = [r for r in lock.get("records", []) if r.get("id") == name]
            if len(records) != 1:
                raise FetchRefusal("canonical-source-unverified", f"Canonical source identity for {name} is ambiguous or absent.")
            record = records[0]
            evidence = record.get("evidence") or {}
            digest = record.get("sha256")
            size = evidence.get("artifact_bytes_measured")
            if (record.get("install_status") not in {"verification-required", "download-only"}
                    or not isinstance(digest, str) or not _SHA256.fullmatch(digest)
                    or evidence.get("artifact_sha256_local") != digest
                    or evidence.get("local_equals_publisher") is not True
                    or evidence.get("asset_sha256_publisher") not in {digest, "sha256:" + digest}
                    or record.get("closure_state") != "measured"
                    or isinstance(size, bool) or not isinstance(size, int) or size <= 0
                    or record.get("architecture") != "amd64"):
                raise FetchRefusal("canonical-source-unverified", f"Canonical source for {name} lacks a consistent measured artifact pin.")
            url = _https(evidence.get("asset_url"))
            if not urlsplit(url).path.endswith((".tar.gz", ".tar.xz", ".tar.bz2", ".tar")):
                raise FetchRefusal("canonical-format-unsupported", "This compatibility pull supports inspected tar archives only.")
            # The source URL encodes repository + immutable release tag. Reuse
            # that exact tag for the approved license document, rather than main.
            selected = entries[name]
            license_url = selected.get("license_url")
            asset_path = urlsplit(url).path.split("/")
            if (urlsplit(url).hostname == "github.com" and len(asset_path) >= 7
                    and asset_path[3:5] == ["releases", "download"]):
                license_file = selected.get("canonical_license_file")
                if not isinstance(license_file, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", license_file):
                    raise FetchRefusal("canonical-source-unverified", "Canonical license document is not identified.")
                license_url = ("https://raw.githubusercontent.com/" + "/".join(asset_path[1:3])
                               + "/" + asset_path[5] + "/" + license_file)
            entries[name] = validate_entry({**selected, "version": record["version"], "license_url": license_url,
                "license": record["license"], "url": url, "sha256": digest, "size_bytes": size,
                "exact_size": True, "delivery_mode": "download-only", "source_id": name,
                "source_status": record["install_status"],
                "source_requires_verification": bool(record.get("requires_verification", True)),
                "architecture": record["architecture"],
                "install_hint": "Verified download only; installation eligibility remains with the maintained App Packs record."})
    entries = {name: validate_entry(raw) for name, raw in entries.items()}
    deferred = data.get("repo_deferred", [])
    if not isinstance(deferred, list) or any(
        not isinstance(item, dict) or not item.get("name") or not item.get("package") for item in deferred
    ):
        raise FetchRefusal("invalid-manifest", "Fetch manifest repo_deferred must list name/package pairs.")
    return {"entries": entries, "repo_deferred": deferred}


def plan_pull(entry: dict[str, Any]) -> dict[str, Any]:
    """Return the pre-pull summary (license + size) shown before confirmation."""
    return {
        "name": entry["name"], "version": entry["version"], "kind": entry["kind"],
        "license": entry["license"], "license_url": entry["license_url"],
        "size_bytes": entry["size_bytes"], "install_hint": entry["install_hint"],
        "accounts": entry["accounts"], "telemetry": entry["telemetry"],
        "update_path": entry["update_path"],
        "delivery_mode": entry.get("delivery_mode", "reviewed-install-plan"),
        "source_status": entry.get("source_status"),
        "source_requires_verification": entry.get("source_requires_verification"),
    }


def _url_chunks(url: str, cap: int, opener: Callable[[str], bytes] | None):
    """Enforce HTTPS at every redirect and stream with a fixed allocation bound."""
    _https(url)
    try:
        if opener is not None:
            body = opener(url)
            if not isinstance(body, bytes):
                raise FetchRefusal("invalid-response", "Download transport did not return bytes.")
            if len(body) > cap:
                raise FetchRefusal("oversize", "Download exceeds its declared byte limit.")
            for offset in range(0, len(body), 65536):
                yield body[offset:offset + 65536]
            return
        transport = _urllib_request.build_opener(_HTTPSOnlyRedirect())
        with transport.open(url, timeout=30) as response:
            _https(response.geturl())
            header = response.headers.get("Content-Length")
            expected = None
            if header is not None:
                if not header.isascii() or not header.isdecimal():
                    raise FetchRefusal("invalid-response", "Source declared an invalid Content-Length.")
                expected = int(header)
                if expected > cap:
                    raise FetchRefusal("oversize", "Source declared a payload above its byte limit.")
            total = 0
            while True:
                block = response.read(min(65536, cap - total + 1))
                if not block:
                    break
                total += len(block)
                if total > cap:
                    raise FetchRefusal("oversize", "Download exceeds its declared byte limit.")
                yield block
            if expected is not None and total != expected:
                raise FetchRefusal("size-mismatch", "Source payload length differs from Content-Length.")
    except FetchRefusal:
        raise
    except Exception as exc:
        raise FetchRefusal("unreachable", "Download source is unreachable or interrupted.") from exc


def _read_url(url: str, cap: int, opener: Callable[[str], bytes] | None) -> bytes:
    return b"".join(_url_chunks(url, cap, opener))


def fetch_license(entry: dict[str, Any], opener: Callable[[str], bytes] | None = None) -> bytes:
    """Fetch bounded license text first; refuse when it cannot be shown."""
    body = _read_url(entry["license_url"], LICENSE_FETCH_CAP, opener)
    if not body:
        raise FetchRefusal("license-unavailable", f"License for {entry['name']} could not be fetched.")
    return body


def download(entry: dict[str, Any], staging_dir: str | Path = STAGING_DIR,
             opener: Callable[[str], bytes] | None = None) -> Path:
    """Stream one artifact into an exclusive private stage; never replace files."""
    target_dir = Path(staging_dir).absolute()
    if _in_user_scope(str(target_dir)) or _in_user_scope(str(target_dir.resolve())):
        raise FetchRefusal("user-scope-target", "Fetch staging must stay on system paths.")
    if any(p.is_symlink() for p in (target_dir, *target_dir.parents)):
        raise FetchRefusal("unsafe-staging", "Fetch staging must not traverse symlinks.")
    # New stages must not inherit group-write from a normal collaborative umask.
    # Existing directories retain their permissions and are checked below.
    target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = target_dir.stat()
    if (hasattr(os, "getuid") and metadata.st_uid != os.getuid()) or stat.S_IMODE(metadata.st_mode) & 0o022:
        raise FetchRefusal("unsafe-staging", "Fetch staging must be owned by its caller and not group/world writable.")
    filename = unquote(urlsplit(_https(entry["url"])).path.rsplit("/", 1)[-1])
    if not filename or filename in {".", ".."} or any(c in filename for c in ("/", "\\", "\0", "\n", "\r")):
        raise FetchRefusal("unsafe-filename", "Fetch source has an unsafe artifact filename.")
    staged = target_dir / filename
    if staged.exists() or staged.is_symlink():
        raise FetchRefusal("staging-exists", "A staged artifact already occupies this exact name.")
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    directory = os.open(target_dir, flags)
    temporary = "." + filename + ".partial-" + secrets.token_hex(8)
    created = False
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=directory)
        created = True
        total = 0
        with os.fdopen(fd, "wb") as stream:
            for block in _url_chunks(entry["url"], entry["size_bytes"], opener):
                stream.write(block)
                total += len(block)
            if not total:
                raise FetchRefusal("unreachable", "Download returned no artifact bytes.")
            if entry.get("exact_size") and total != entry["size_bytes"]:
                raise FetchRefusal("size-mismatch", "Download differs from the measured canonical artifact size.")
            stream.flush()
            os.fsync(stream.fileno())
        # link() publishes without overwrite; an adversarial/racing name is kept.
        os.link(temporary, filename, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        return staged
    except FileExistsError as exc:
        raise FetchRefusal("staging-exists", "A concurrent artifact occupies this exact name.") from exc
    finally:
        if created:
            os.unlink(temporary, dir_fd=directory)
        os.close(directory)


def _signature_covers(digest: str, filename: str, signature: bytes) -> bool:
    try:
        text = signature.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return False
    candidates = {f"{digest}  {filename}", f"{digest} *{filename}", f"SHA256 ({filename}) = {digest}"}
    return any(line.strip() in candidates or line.strip().lower() in {c.lower() for c in candidates}
               for line in text.splitlines())


def verify_artifact(staged: str | Path, entry: dict[str, Any],
                    opener: Callable[[str], bytes] | None = None) -> str:
    """Verify sha256 (plus the release checksum file) BEFORE any install."""
    if entry.get("sha256") is None:
        raise FetchRefusal("hash-not-pinned", f"Fetch entry {entry['name']} is not pinned; refusing pull.")
    hasher = hashlib.sha256()
    with Path(staged).open("rb") as source:
        for block in iter(lambda: source.read(65536), b""):
            hasher.update(block)
    digest = hasher.hexdigest()
    if digest != entry["sha256"]:
        raise FetchRefusal("hash-mismatch", f"Hash mismatch for {entry['name']}; refusing install.")
    if entry.get("signature_url"):
        signature = _read_url(entry["signature_url"], SIGNATURE_FETCH_CAP, opener)
        if hashlib.sha256(signature).hexdigest() != entry["signature_sha256"]:
            raise FetchRefusal("signature-mismatch", f"Release checksum file for {entry['name']} failed verification.")
        filename = entry["url"].rstrip("/").rsplit("/", 1)[-1]
        if not _signature_covers(digest, filename, signature):
            raise FetchRefusal("signature-mismatch", f"Release checksum file does not cover {filename}.")
    return digest


def _run_architecture_metadata(argv: list[str]) -> tuple[int, str]:
    """Read-only metadata probe: absolute argv, no shell, nothing extracted."""
    completed = subprocess.run(argv, capture_output=True, text=True, timeout=ARCH_METADATA_TIMEOUT)
    return completed.returncode, completed.stdout


def _metadata_tokens(run: ArchitectureRun, argv: list[str], reason: str, message: str) -> list[str]:
    try:
        code, output = run(argv)
    except Exception as exc:
        raise FetchRefusal(reason, message) from exc
    if code != 0:
        raise FetchRefusal(reason, message)
    return [token for token in output.split() if token]


def _declared_architecture(run: ArchitectureRun, staged: str | Path, name: str) -> str:
    """Read the deb's control Architecture field only; its payload is never inspected."""
    reason = "deb-inspection-failed"
    message = f"Could not read the control metadata of {name}; refusing install."
    tokens = _metadata_tokens(run, [DPKG_DEB_PATH, "--field", str(staged), "Architecture"], reason, message)
    if len(tokens) != 1 or not _ARCHITECTURE.fullmatch(tokens[0]):
        raise FetchRefusal("deb-metadata-malformed",
                           f"Control metadata for {name} has no usable Architecture field.")
    return tokens[0]


def _supported_architectures(run: ArchitectureRun, name: str) -> set[str]:
    reason = "arch-metadata-unavailable"
    message = f"Host architecture metadata is unavailable; refusing install for {name}."
    native = _metadata_tokens(run, [DPKG_PATH, "--print-architecture"], reason, message)
    if len(native) != 1 or not _ARCHITECTURE.fullmatch(native[0]):
        raise FetchRefusal(reason, message)
    foreign = _metadata_tokens(run, [DPKG_PATH, "--print-foreign-architectures"], reason, message)
    if not all(_ARCHITECTURE.fullmatch(token) for token in foreign):
        raise FetchRefusal(reason, message)
    return set(native) | set(foreign)


def guard_deb_architecture(entry: dict[str, Any], staged: str | Path,
                           run: ArchitectureRun | None = None) -> str | None:
    """Refuse an upstream deb this host cannot install, before any install argv exists.

    Reads control metadata only (Architecture) plus the host's native and foreign
    architectures; nothing is extracted, installed or downloaded, and a manifest
    architecture field is never trusted or required. `all` and any supported
    architecture pass; absent, malformed or unreadable metadata fails closed.
    Non deb-upstream kinds are out of scope and pass through untouched.
    """
    if entry.get("kind") != "deb-upstream":
        return None
    run = run or _run_architecture_metadata
    name = entry.get("name", "fetch entry")
    architecture = _declared_architecture(run, staged, name)
    if architecture == DEB_ARCH_ALL:
        return architecture
    if architecture not in _supported_architectures(run, name):
        raise FetchRefusal(
            "deb-architecture-unsupported",
            f"{name} targets {architecture}, which this host cannot install; refusing install.",
        )
    return architecture


def guard_members(entry: dict[str, Any], members: list[str] | None) -> None:
    """Refuse payloads that would write outside system prefixes or user scope."""
    if not members:
        if entry["kind"] == "tarball-bin":
            raise FetchRefusal("unverified-payload", f"Tarball payload for {entry['name']} must be listed before install.")
        return
    for member in members:
        if not isinstance(member, str) or not member:
            raise FetchRefusal("outside-system-prefix", f"Empty payload path for {entry['name']}.")
        if ".." in member.split("/") or not member.startswith("/"):
            raise FetchRefusal("outside-system-prefix", f"Payload path escapes system prefixes: {member}.")
        if _in_user_scope(member) or not _in_system_prefix(member):
            raise FetchRefusal(
                "outside-system-prefix" if not _in_user_scope(member) else "user-scope-target",
                f"Payload path is not a system prefix: {member}.",
            )
        if any(part.startswith(".") for part in member.split("/") if part):
            raise FetchRefusal("user-scope-target", f"Payload must never write dotfiles: {member}.")


def _archive_prefix(entry: dict[str, Any], name: str) -> str:
    """The fixed install prefix every archive member and link target must stay in."""
    prefix = entry.get("install_prefix")
    if not isinstance(prefix, str) or not _in_system_prefix(prefix) or _in_user_scope(prefix):
        raise FetchRefusal(
            "outside-system-prefix",
            f"Fetch entry {name} has no usable install prefix for its tarball.",
        )
    return posixpath.normpath(prefix)


def _archive_typeflag(member: tarfile.TarInfo) -> bytes:
    flag = member.type
    if isinstance(flag, str):
        flag = flag.encode("utf-8", "surrogatepass")
    if flag in (b"", tarfile.AREGTYPE):
        return tarfile.REGTYPE
    return flag[:1]


def _archive_path(raw: Any, base: str, prefix: str, name: str, label: str) -> str:
    """Resolve one archive path lexically under base, refusing any escape from prefix."""
    if not isinstance(raw, str) or not raw or any(char in raw for char in _ARCHIVE_UNSAFE_CHARS):
        raise FetchRefusal("malformed-archive", f"Tarball for {name} has {label} with an unusable path.")
    if len(raw.encode("utf-8", "surrogatepass")) > ARCHIVE_MAX_NAME_BYTES:
        raise FetchRefusal("archive-limit", f"Tarball for {name} has an over-long {label}.")
    if raw.startswith("/") or _ARCHIVE_DRIVE.match(raw):
        resolved = posixpath.normpath(raw)
        if _in_user_scope(resolved):
            raise FetchRefusal("user-scope-target", f"{label} of {name} targets user scope: {raw}.")
        raise FetchRefusal(
            "outside-system-prefix", f"{label} of {name} is an absolute path outside {prefix}: {raw}.")
    if any(part == ".." for part in raw.split("/")):
        raise FetchRefusal(
            "outside-system-prefix", f"{label} of {name} walks out of its directory: {raw}.")
    resolved = posixpath.normpath(posixpath.join(base, raw))
    if _in_user_scope(resolved):
        raise FetchRefusal("user-scope-target", f"{label} of {name} targets user scope: {raw}.")
    if resolved != prefix and not resolved.startswith(prefix + "/"):
        raise FetchRefusal(
            "outside-system-prefix", f"{label} of {name} escapes the install prefix {prefix}: {raw}.")
    return resolved


def _archive_relative(resolved: str, prefix: str) -> str:
    return "" if resolved == prefix else resolved[len(prefix) + 1:]


def _archive_pivot_check(relative: str, symlinks: set[str], name: str, label: str) -> None:
    """Refuse a path that tar would write through a symlink the same archive declares."""
    parts = [part for part in relative.split("/") if part]
    for depth in range(1, len(parts)):
        ancestor = "/".join(parts[:depth])
        if ancestor in symlinks:
            raise FetchRefusal(
                "symlink-pivot",
                f"{label} of {name} would be written through the archive's own symlink: {ancestor}.",
            )


def _archive_link_check(member: tarfile.TarInfo, resolved: str, prefix: str, name: str,
                        label: str, symlinks: set[str], seen: dict[str, bytes]) -> None:
    """Validate one link member's target against the prefix and the declared symlinks."""
    # A symlink target is relative to the link's own directory; a hard-link target is
    # relative to the archive root, because that is how tar resolves each of them.
    base = posixpath.dirname(resolved) if member.issym() else prefix
    target = _archive_path(member.linkname, base, prefix, name, f"{label} target {member.linkname!r}")
    target_relative = _archive_relative(target, prefix)
    _archive_pivot_check(target_relative, symlinks, name, f"{label} {member.name!r}")
    if member.issym():
        if target == resolved:
            raise FetchRefusal("symlink-pivot", f"Symlink {member.name!r} of {name} points at itself.")
        symlinks.add(_archive_relative(resolved, prefix))
        return
    if seen.get(target) != tarfile.REGTYPE:
        raise FetchRefusal(
            "malformed-archive",
            f"Hard link {member.name!r} of {name} does not repeat an earlier regular file in {prefix}.",
        )


def _archive_member_check(member: tarfile.TarInfo, prefix: str, name: str,
                          symlinks: set[str], seen: dict[str, bytes]) -> None:
    """Validate a single member header against the prefix and the members seen so far."""
    flag = _archive_typeflag(member)
    if flag not in ARCHIVE_MEMBER_TYPES:
        raise FetchRefusal(
            "unsupported-archive-entry",
            f"Tarball for {name} contains an unsupported entry type {flag!r}: {member.name!r}.",
        )
    label = {tarfile.REGTYPE: "Member", tarfile.DIRTYPE: "Directory",
             tarfile.SYMTYPE: "Symlink", tarfile.LNKTYPE: "Hard link"}[flag]
    if member.size < 0:
        raise FetchRefusal(
            "malformed-archive", f"Tarball for {name} declares a negative size for {member.name!r}.")
    if flag != tarfile.REGTYPE and member.size:
        raise FetchRefusal(
            "malformed-archive",
            f"{label} {member.name!r} of {name} declares {member.size} payload bytes for a non-regular entry.")
    resolved = _archive_path(member.name, prefix, prefix, name, f"{label} {member.name!r}")
    relative = _archive_relative(resolved, prefix)
    if relative == "" and flag != tarfile.DIRTYPE:
        raise FetchRefusal(
            "outside-system-prefix",
            f"{label} {member.name!r} of {name} would replace the install prefix {prefix}.")
    _archive_pivot_check(relative, symlinks, name, f"{label} {member.name!r}")
    if flag in (tarfile.SYMTYPE, tarfile.LNKTYPE):
        if not member.linkname:
            raise FetchRefusal("malformed-archive", f"{label} {member.name!r} of {name} declares no target.")
        _archive_link_check(member, resolved, prefix, name, label, symlinks, seen)
    previous = seen.get(resolved)
    if previous is not None and not (previous == flag == tarfile.DIRTYPE):
        raise FetchRefusal(
            "duplicate-member",
            f"Tarball for {name} writes {resolved} twice ({previous!r} then {flag!r}).",
        )
    seen[resolved] = flag


def _archive_read(stream: Any, count: int, name: str) -> bytes:
    """Read up to `count` decompressed bytes and return them; the caller charged them first.

    `count` is never larger than one bounded record, so this is the only place where the
    inspector allocates more than a header block, and it allocates exactly what a budget
    already approved. A member's payload is skipped instead of read.
    """
    buf = bytearray()
    while len(buf) < count:
        try:
            chunk = stream.read(count - len(buf))
        except FetchRefusal:
            raise  # a refusal the container itself raised is already the honest answer
        except ARCHIVE_STREAM_ERRORS as exc:
            raise FetchRefusal(
                "malformed-archive", f"Tarball for {name} is truncated or corrupt.") from exc
        if not chunk:
            break
        buf += chunk
    return bytes(buf)


def _archive_record(stream: Any, extent: int, name: str, label: str) -> bytes:
    """Read a whole metadata record whose extent the budget has already approved."""
    record = _archive_read(stream, extent, name)
    if len(record) != extent:
        raise FetchRefusal("malformed-archive", f"Tarball for {name} cuts its {label} short.")
    return record


def _archive_blocks(size: int, name: str, label: str) -> int:
    """Round a declared length up to whole tar blocks, refusing an unusable claim."""
    if size < 0:
        raise FetchRefusal(
            "malformed-archive", f"Tarball for {name} declares a negative size for its {label}.")
    blocks, remainder = divmod(size, tarfile.BLOCKSIZE)
    return (blocks + 1) * tarfile.BLOCKSIZE if remainder else blocks * tarfile.BLOCKSIZE


def _archive_skip(stream: Any, count: int, name: str) -> None:
    """Move past `count` payload bytes without holding them."""
    if count <= 0:
        return
    try:
        if stream.seekable():
            stream.seek(stream.tell() + count)
            return
    except ARCHIVE_STREAM_ERRORS:
        pass  # fall back to discarding, one bounded chunk at a time
    remaining = count
    while remaining:
        try:
            chunk = stream.read(min(ARCHIVE_SKIP_CHUNK, remaining))
        except FetchRefusal:
            raise  # the container's own refusal outranks a re-labelled one
        except ARCHIVE_STREAM_ERRORS as exc:
            raise FetchRefusal(
                "malformed-archive", f"Tarball for {name} is truncated or corrupt.") from exc
        if not chunk:
            break
        remaining -= len(chunk)


class _ArchiveBudget:
    """Charges bounded decompressed inspection work before the scanner touches the bytes.

    Every charge is computed from the 512-byte header block that declares the extent which
    follows it, so an oversized PAX/GNU metadata record or a huge declared payload is refused
    before a single byte of that extent is read or skipped. This is where the ceilings bite;
    there is no second, post-parse check behind it.
    """

    def __init__(self, name: str):
        self.name = name
        self.members = 0
        self.metadata_bytes = 0
        self.declared = 0
        self.inspected = 0

    def charge_work(self, count: int, what: str) -> None:
        self.inspected += count
        if self.inspected > ARCHIVE_MAX_EXPANDED_BYTES:
            raise FetchRefusal(
                "archive-limit",
                f"Tarball for {self.name} needs more than {ARCHIVE_MAX_EXPANDED_BYTES} "
                f"bytes of decompressed {what} to inspect.")

    def charge_header(self) -> None:
        """Charge one header block: every record in the archive costs its block to inspect."""
        self.charge_work(tarfile.BLOCKSIZE, "header bytes")

    def charge_member(self) -> None:
        self.members += 1
        if self.members > ARCHIVE_MAX_MEMBERS:
            raise FetchRefusal(
                "archive-limit",
                f"Tarball for {self.name} declares more than {ARCHIVE_MAX_MEMBERS} members.")

    def charge_payload(self, size: int) -> None:
        """Charge the payload a member declares, the way the expansion ceiling always has."""
        count = max(size, 0)
        self.declared += count
        if self.declared > ARCHIVE_MAX_EXPANDED_BYTES:
            raise FetchRefusal(
                "archive-limit",
                f"Tarball for {self.name} declares more than {ARCHIVE_MAX_EXPANDED_BYTES} "
                "bytes to expand.")
        self.charge_work(count, "payload bytes")

    def charge_metadata(self, extent: int, label: str, chain: int) -> None:
        """Approve a metadata record: per entry, per member chain, aggregate, then work."""
        if extent > ARCHIVE_MAX_ENTRY_METADATA_BYTES:
            raise FetchRefusal(
                "archive-limit",
                f"Tarball for {self.name} declares a {label} of {extent} bytes, over the "
                f"{ARCHIVE_MAX_ENTRY_METADATA_BYTES} byte per-entry metadata limit.")
        if chain > ARCHIVE_MAX_METADATA_PER_MEMBER:
            raise FetchRefusal(
                "archive-limit",
                f"Tarball for {self.name} chains more than {ARCHIVE_MAX_METADATA_PER_MEMBER} "
                "metadata headers in front of one member.")
        self.metadata_bytes += extent
        if self.metadata_bytes > ARCHIVE_MAX_METADATA_BYTES:
            raise FetchRefusal(
                "archive-limit",
                f"Tarball for {self.name} carries more than {ARCHIVE_MAX_METADATA_BYTES} "
                "bytes of archive metadata.")
        self.charge_work(extent, "metadata bytes")


def _archive_text(raw: bytes) -> str:
    """Decode a metadata field the way tarfile does: strict utf-8, else surrogateescape."""
    try:
        return raw.decode("utf-8", "strict")
    except UnicodeDecodeError:
        return raw.decode(ARCHIVE_ENCODING, ARCHIVE_ERRORS)


def _archive_pax_fields(record: bytes, name: str, label: str) -> dict[str, str]:
    """Split a PAX header record into fields, refusing one that is not framed as one.

    Repeats of a keyword across separate records are the walker's business (it resolves them
    the way GNU tar does); repeats inside this one record are refused when they name the
    path, link target or size, because GNU tar honours the first such value in a global
    record and the last one in an extended record, and no reader should guess which the
    installed tar will apply.
    """
    fields: dict[str, str] = {}
    position = 0
    while position < len(record) and record[position] != 0x00:
        match = _PAX_RECORD_PREFIX.match(record, position)
        if match is None:
            raise FetchRefusal(
                "malformed-archive", f"Tarball for {name} has a malformed PAX header.")
        length = int(match.group(1))
        if length < 5 or position + length > len(record):
            raise FetchRefusal(
                "malformed-archive", f"Tarball for {name} has a malformed PAX header.")
        last = match.start(1) + length - 1
        keyword, equals, value = record[match.end(1) + 1:last].partition(b"=")
        if not keyword or equals != b"=" or record[last] != 0x0A:
            raise FetchRefusal(
                "malformed-archive", f"Tarball for {name} has a malformed PAX header.")
        key = _archive_text(keyword)
        if key in fields and key in ARCHIVE_DECISIVE_PAX_KEYS:
            raise FetchRefusal(
                "ambiguous-metadata",
                f"Tarball for {name} declares {key!r} twice in one {label}; its GNU tar "
                "reader would resolve that differently for a global and an extended "
                "record, so it is refused instead of guessed.")
        fields[key] = _archive_text(value)
        if len(fields) > ARCHIVE_MAX_PAX_FIELDS:
            raise FetchRefusal(
                "archive-limit",
                f"Tarball for {name} declares a PAX header with more than "
                f"{ARCHIVE_MAX_PAX_FIELDS} fields.")
        position += length
    if ARCHIVE_SPARSE_KEYS & fields.keys():
        raise FetchRefusal(
            "unsupported-archive-entry",
            f"Tarball for {name} declares a sparse entry, which this guard cannot inspect.")
    return fields


def _archive_long_value(record: bytes) -> str:
    """Read the one path a GNU long-name or long-link record carries, as tar decodes it."""
    return tarfile.nts(record, ARCHIVE_ENCODING, ARCHIVE_ERRORS)


def _archive_pax_size(value: str, name: str) -> int:
    """Read a PAX size override the way tar does: a non-negative decimal byte count."""
    try:
        size = int(value, 10)
    except ValueError:
        raise FetchRefusal(
            "malformed-archive",
            f"Tarball for {name} declares an unusable size in its PAX header.") from None
    if size < 0:
        raise FetchRefusal(
            "malformed-archive",
            f"Tarball for {name} declares a negative size in its PAX header.")
    return size


def _archive_apply_metadata(member: tarfile.TarInfo, fields: dict[str, str], name: str) -> None:
    """Point the member at the path, link target and size its metadata headers declare.

    `fields` is already resolved by the walker, which nests the records the way GNU tar does;
    a PAX size override also moves where tar believes the next header starts, so the walk
    advances by the overridden size, exactly as the reader does.
    """
    if not fields:
        return
    path = fields.get("path")
    if path is not None:
        member.name = path.rstrip("/")
    linkpath = fields.get("linkpath")
    if linkpath is not None:
        member.linkname = linkpath
    size = fields.get("size")
    if size is not None:
        member.size = _archive_pax_size(size, name)
    member.pax_headers = dict(fields)


class _XzBoundedStream:
    """Read an .xz container with a hard ceiling on the decoder's own memory.

    `lzma.LZMAFile` hands liblzma no memory limit at all, so the decoder allocates whatever
    dictionary the stream header names - and that header is under 30 bytes long, which means
    no size ceiling on the archive can bound it: a 168-byte file naming a 4 GiB dictionary
    produced a MemoryError here rather than a refusal. liblzma checks `memlimit` while it
    parses the block header, so an over-large dictionary is refused before it is allocated.

    Input and output only ever pass through in bounded chunks: every `decompress` call carries
    a `max_length`, because a call without one expands its whole input in a single allocation -
    a bounded container is not thereby a bounded decoded output, and liblzma's `memlimit` caps
    only the dictionary, never the output buffer a caller is handed. Concatenated streams, which
    both `xz` and `tar` accept, are decoded one bounded stream at a time, and the all-null
    padding XZ file format 2.2 allows between or after them is consumed instead of being
    mistaken for a new header. Padding that is not a whole multiple of four, nonzero garbage
    where a stream should start, padding before the first stream, and a stream that stops short
    of its own end, are malformed archives.
    """

    def __init__(self, handle: Any, name: str):
        self._handle = handle
        self._name = name
        self._decoder: lzma.LZMADecompressor | None = None
        self._input = b""
        self._decoded = bytearray()
        self._done = False
        self._completed_stream = False
        self._padding_mod = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def close(self) -> None:
        self._decoder = None
        self._input = b""
        self._decoded = bytearray()
        self._done = True
        self._completed_stream = False
        self._padding_mod = 0

    def _malformed(self, message: str, exc: BaseException | None = None) -> NoReturn:
        refusal = FetchRefusal("malformed-archive", f"Tarball for {self._name} {message}.")
        if exc is not None:
            raise refusal from exc
        raise refusal

    def _refill(self) -> None:
        """Take one bounded chunk of container bytes, refusing a stream that stops early."""
        try:
            chunk = self._handle.read(ARCHIVE_XZ_INPUT_CHUNK)
        except ARCHIVE_STREAM_ERRORS as exc:
            self._malformed("cannot be read from its xz container", exc)
        if not chunk:
            if self._decoder is not None:
                self._malformed("stops inside an xz stream")
            return
        self._input += chunk

    def _consume_padding(self) -> None:
        """Drain the all-null padding XZ allows between or after completed streams.

        Called only once at least one stream has reached its own end, which is what keeps
        leading padding out: a container that starts with null bytes has no completed stream
        to be padding after, so those bytes still go to a decoder and are refused as a damaged
        stream. Only the run's length modulo four is carried, and it is carried across input
        chunks without accumulating the padding itself - `self._input` is emptied as the nulls
        are validated, so a run spanning many chunks never grows this reader.

        On return the container has ended on a whole padding run (`self._done`) or
        `self._input` starts at a non-null byte, which is the next stream's header.
        """
        while True:
            nulls = len(self._input) - len(self._input.lstrip(b"\0"))
            if nulls:
                self._padding_mod = (self._padding_mod + nulls) % ARCHIVE_XZ_PADDING_ALIGNMENT
                self._input = self._input[nulls:]
            if self._input:
                if self._padding_mod:
                    self._malformed("has stream padding that is not a multiple of "
                                    f"{ARCHIVE_XZ_PADDING_ALIGNMENT} bytes")
                self._padding_mod = 0
                return
            self._refill()  # one bounded chunk; a decoder-less refill at EOF returns quietly
            if not self._input:
                if self._padding_mod:
                    self._malformed("has stream padding that is not a multiple of "
                                    f"{ARCHIVE_XZ_PADDING_ALIGNMENT} bytes")
                self._padding_mod = 0
                self._done = True
                return

    def _decode_more(self, room: int) -> None:
        """Produce at most `room` further decompressed bytes, never a whole stream at once.

        `room` is what the caller still needs, so `self._decoded` never grows past one bounded
        chunk no matter how far its compressed input would expand. The three decoder states are
        distinct and must not be confused: `needs_input` False means the bytes already handed in
        are still being worked on inside liblzma, and the only way to release more output is
        `decompress(b"")` - reading the handle or re-feeding `self._input` there would duplicate
        or corrupt the stream. A stream that reaches `eof` leaves whatever follows it (the next
        concatenated stream, or padding the container reader must still see) in `unused_data`.
        """
        if self._decoder is None:
            if not self._input:
                self._refill()
            if not self._input:
                self._done = True
                return
            if self._completed_stream:
                self._consume_padding()
                if self._done:
                    return
            self._decoder = lzma.LZMADecompressor(
                format=lzma.FORMAT_XZ, memlimit=ARCHIVE_MAX_XZ_DECODER_MEMORY_BYTES)
            data = self._input
        elif self._decoder.needs_input:
            if not self._input:
                # The decoder still expects bytes: a handle at its end mid-stream is truncated,
                # which _refill refuses rather than returning an empty chunk here.
                self._refill()
            data = self._input
        else:
            data = b""  # drain liblzma's own buffer: read nothing, re-feed nothing
        try:
            produced = self._decoder.decompress(data, max_length=room)
        except lzma.LZMAError as exc:
            message = str(exc)
            if "memory" in message.lower():
                raise FetchRefusal(
                    "archive-limit",
                    f"Tarball for {self._name} declares an xz stream needing more than "
                    f"{ARCHIVE_MAX_XZ_DECODER_MEMORY_BYTES} bytes of decoder memory: {message}.",
                ) from exc
            self._malformed(f"holds a damaged xz stream: {message}", exc)
        except EOFError as exc:
            self._malformed("holds an xz stream that ended too early", exc)
        self._decoded += produced
        self._input = self._decoder.unused_data
        if self._decoder.eof:
            self._decoder = None
            self._completed_stream = True

    def read(self, size: int = -1) -> bytes:
        """Return up to `size` decompressed bytes, never more than one bounded chunk.

        Each `_decode_more` step is charged only for the bytes still missing, so repeated small
        reads of a highly compressible stream drain the decoder one bounded step at a time
        instead of expanding the whole container into this reader at once.
        """
        want = ARCHIVE_XZ_INPUT_CHUNK if size is None or size < 0 else min(int(size), ARCHIVE_XZ_INPUT_CHUNK)
        while len(self._decoded) < want and not self._done:
            self._decode_more(want - len(self._decoded))
        if not self._decoded:
            return b""
        take = bytes(self._decoded[:want])
        del self._decoded[:len(take)]
        return take


def _archive_container(handle: Any, name: str) -> Any:
    """Return a stream over the archive's own bytes, or refuse an unsupported container.

    The container is chosen here, from the bytes, and the scanner is the only reader of the
    decompressed stream: nothing is handed to a parser that has not already been charged
    against the inspection budgets. gzip and bzip2 are the containers this interpreter
    decompresses as-is, and xz gets the bounded reader above, because its decoder memory is
    a property of a header too short for any size budget to bound; a zstd tarball is refused
    honestly rather than guessed at from its name.
    """
    try:
        magic = handle.read(6)
        handle.seek(0)
    except OSError as exc:
        raise FetchRefusal(
            "malformed-archive", f"Tarball for {name} cannot be read for inspection.") from exc
    if magic.startswith(_ARCHIVE_ZSTD_MAGIC):
        raise FetchRefusal(
            "malformed-archive",
            f"Tarball for {name} is zstd-compressed, which this interpreter cannot inspect.")
    try:
        if magic.startswith(_ARCHIVE_GZIP_MAGIC):
            return gzip.GzipFile(fileobj=handle)
        if magic.startswith(_ARCHIVE_BZIP2_MAGIC):
            return bz2.BZ2File(handle)
        if magic.startswith(_ARCHIVE_XZ_MAGIC):
            return _XzBoundedStream(handle, name)
    except ARCHIVE_STREAM_ERRORS as exc:
        raise FetchRefusal(
            "malformed-archive", f"Tarball for {name} holds no readable tar archive.") from exc
    return handle


def _archive_header(block: bytes, name: str) -> tarfile.TarInfo:
    """Decode one header block; tarfile reads no archive stream, only this 512-byte block."""
    try:
        return tarfile.TarInfo.frombuf(block, ARCHIVE_ENCODING, ARCHIVE_ERRORS)
    except ARCHIVE_STREAM_ERRORS as exc:
        raise FetchRefusal(
            "malformed-archive",
            f"Tarball for {name} has a damaged or unreadable member header.") from exc


def _archive_terminator(stream: Any, name: str) -> None:
    """Require the terminating zero blocks tar stops at, so a cut-off tail is not a clean pass.

    The scanner consumes the first zero block and reports the end of the archive; the second
    block is what GNU tar insists on before it will extract anything.
    """
    tail = _archive_read(stream, tarfile.BLOCKSIZE, name)
    if len(tail) != tarfile.BLOCKSIZE or any(byte for byte in tail):
        raise FetchRefusal(
            "malformed-archive", f"Tarball for {name} does not end with its full pair of zero blocks.")


def _archive_container_end(stream: Any, name: str, budget: _ArchiveBudget) -> None:
    """Read the container to its own end so its integrity check has to run.

    tar stops at its pair of zero blocks, but the compressed stream carrying them continues
    past that point and ends with a check of its own: gzip a CRC and length trailer, bzip2 a
    secondary magic and CRC block, xz a block check plus an index. Stopping at the terminator
    and closing with the error suppressed is what let an 80-byte gzip with a bad CRC read as
    a clean archive. The tail is therefore consumed in bounded chunks, charged against the
    same work budget (which is what turns an excessive trailing expansion into a refusal
    rather than an allocation), and the close itself is checked unless a refusal is already
    in flight.
    """
    while True:
        try:
            chunk = stream.read(ARCHIVE_SKIP_CHUNK)
        except FetchRefusal:
            raise  # a bounded decoder already said why this container is unusable
        except ARCHIVE_STREAM_ERRORS as exc:
            raise FetchRefusal(
                "malformed-archive",
                f"Tarball for {name} stops inside its compressed stream.") from exc
        if not chunk:
            break
        budget.charge_work(len(chunk), "container trailer bytes")
    try:
        stream.close()
    except ARCHIVE_STREAM_ERRORS as exc:
        raise FetchRefusal(
            "malformed-archive",
            f"Tarball for {name} has a damaged compressed-stream trailer.") from exc


def _archive_members(stream: Any, prefix: str, name: str) -> None:
    """Walk member headers only, under the member, size, work and metadata ceilings.

    Each header block is charged and only then is the extent it declares read (a metadata
    record) or skipped (a member's payload), so oversized PAX extended/global headers and GNU
    long-name/long-link headers are refused before they are allocated, and the extended
    headers the walk would otherwise ignore are counted too.

    Metadata is resolved the way the reader the install argv uses resolves it. Records are
    kept in the three scopes GNU tar keeps them in - the last value of a keyword wins within
    each scope, a member's own extended record beats every global record whatever their
    order, and a PAX declaration beats the GNU long-name or long-link record in front of the
    same member. Nothing is read past the container's own end: that is checked once the walk
    has stopped at the zero blocks.
    """
    symlinks: set[str] = set()
    seen: dict[str, bytes] = {}
    budget = _ArchiveBudget(name)
    global_fields: dict[str, str] = {}
    extended_fields: dict[str, str] = {}
    long_fields: dict[str, str] = {}
    chain = 0
    while True:
        block = _archive_read(stream, tarfile.BLOCKSIZE, name)
        if len(block) != tarfile.BLOCKSIZE:
            raise FetchRefusal("malformed-archive", f"Tarball for {name} is truncated or corrupt.")
        budget.charge_header()
        if not any(block):
            _archive_terminator(stream, name)
            break
        member = _archive_header(block, name)
        flag = member.type
        if flag in ARCHIVE_METADATA_TYPES:
            chain += 1
            label = ARCHIVE_METADATA_LABELS[flag]
            extent = _archive_blocks(member.size, name, label)
            budget.charge_metadata(extent, label, chain)
            record = _archive_record(stream, extent, name, label)
            if flag in (ARCHIVE_GNU_LONGNAME_TYPE, ARCHIVE_GNU_LONGLINK_TYPE):
                key = "path" if flag == ARCHIVE_GNU_LONGNAME_TYPE else "linkpath"
                long_fields[key] = _archive_long_value(record)
            else:
                fields = _archive_pax_fields(record, name, label)
                if flag == ARCHIVE_PAX_GLOBAL_TYPE:
                    global_fields.update(fields)
                else:
                    extended_fields.update(fields)
            continue
        budget.charge_member()
        _archive_apply_metadata(member, {**long_fields, **global_fields, **extended_fields}, name)
        budget.charge_payload(member.size)
        _archive_member_check(member, prefix, name, symlinks, seen)
        if member.isreg() or flag not in tarfile.SUPPORTED_TYPES:
            _archive_skip(stream, _archive_blocks(member.size, name, f"member {member.name!r}"), name)
        extended_fields = {}
        long_fields = {}
        chain = 0
    _archive_container_end(stream, name, budget)
    if not budget.members:
        raise FetchRefusal("unverified-payload", f"Tarball for {name} lists no payload before install.")


def guard_tarball_archive(entry: dict[str, Any], staged: str | Path) -> None:
    """Refuse a tarball that would write outside its pinned prefix, before any tar argv.

    Only the archive's own headers and metadata records are read, from the already
    hash-verified artifact, and only after the inspection budgets have charged them, so no
    decompressed record is ever allocated before it is bounded. tar is never executed and
    nothing is extracted. Container format is taken from the bytes, never from the file
    name, and the container is read to its own end, so a compressed stream whose trailer is
    damaged, missing or truncated is refused; its decoder is also held to a memory ceiling
    that liblzma applies before it allocates anything. Paths, symlink and hard-link targets
    must stay inside the entry's install prefix and must be the paths GNU tar itself would
    resolve, with repeated or contradictory metadata declarations refused when their own
    resolution is reader-dependent. Absolute paths, parent-directory traversal, user scope,
    symlink pivots, unsupported or special entries, duplicate paths and type conflicts,
    damaged or truncated headers, oversized or chained PAX/GNU metadata and PAX-injected
    paths are refused. Non tarball-bin kinds are out of scope and pass through untouched.
    """
    if entry.get("kind") != "tarball-bin":
        return
    name = entry.get("name", "fetch entry")
    prefix = _archive_prefix(entry, name)
    path = Path(staged)
    try:
        handle = path.open("rb")
        size = handle.seek(0, io.SEEK_END)
        handle.seek(0)
    except OSError as exc:
        raise FetchRefusal("malformed-archive", f"Tarball for {name} cannot be read for inspection.") from exc
    if size > ARCHIVE_MAX_RAW_BYTES:
        handle.close()
        raise FetchRefusal(
            "archive-limit",
            f"Tarball for {name} is larger than the {ARCHIVE_MAX_RAW_BYTES} byte inspection limit.")
    stream: Any = handle
    try:
        stream = _archive_container(handle, name)
        _archive_members(stream, prefix, name)
    finally:
        if stream is not handle:
            try:
                stream.close()
            except ARCHIVE_STREAM_ERRORS:
                # The checked close is part of a completed walk; a close that fails out here
                # only means a refusal was already on its way, and must not replace it.
                pass
        handle.close()


def install_commands(entry: dict[str, Any], staged: str | Path) -> list[list[str]]:
    """Build the allowlisted installer argv (no shell, no curl|sh); never executes.

    Deb architecture refusal happens earlier, in guard_deb_architecture(), so no
    wrong-architecture deb reaches this argv builder through the pull flow. Tarball
    members are likewise inspected earlier, in guard_tarball_archive(), so no
    prefix-escaping archive reaches the /bin/tar argv through the pull flow.
    """
    if entry.get("delivery_mode") == "download-only":
        return []
    target = str(staged)
    if _in_user_scope(target):
        raise FetchRefusal("user-scope-target", "Staged artifact must stay on system paths.")
    if entry["kind"] == "deb-upstream":
        return [["/usr/bin/dpkg", "-i", target]]
    if entry["kind"] == "tarball-bin":
        return [["/bin/tar", "-x", "-C", entry["install_prefix"], "-f", target]]
    raise FetchRefusal(
        "apt-repo-needs-review-note" if not entry.get("review_note") else "apt-repo-manual",
        f"Fetch entry {entry['name']} adds its reviewed apt source first; apt installs it afterwards.",
    )


def apt_source_request(entry: dict[str, Any]) -> dict[str, Any]:
    """Return the reviewed-source request data; never adds a source implicitly."""
    if entry["kind"] != "apt-repo":
        raise FetchRefusal("invalid-manifest", f"Fetch entry {entry['name']} is not an apt-repo entry.")
    if not entry.get("review_note"):
        raise FetchRefusal("apt-repo-needs-review-note", f"Fetch entry {entry['name']} has no review note.")
    return {"name": entry["name"], "review_note": entry["review_note"]}


def _tokens(version: str) -> list[tuple[int, Any]]:
    return [(1, int(t)) if t.isdigit() else ((0, "") if t == "~" else (2, t.lower()))
            for t in re.findall(r"~|\d+|[A-Za-z]+", version)]


def compare_versions(left: str, right: str) -> int:
    """Numeric-aware version ordering for upstream pins (-1/0/1)."""
    a, b = _tokens(left), _tokens(right)
    for i in range(max(len(a), len(b))):
        x = a[i] if i < len(a) else None
        y = b[i] if i < len(b) else None
        if x == y:
            continue
        if x is None:
            return 1 if y == (0, "") else -1
        if y is None:
            return -1 if x == (0, "") else 1
        return 1 if x > y else -1
    return 0


def _load_state(state_path: str | Path) -> dict[str, Any]:
    path = Path(state_path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise FetchRefusal("corrupt-state", "Installed fetch record is corrupt.") from exc
    if not isinstance(data, dict):
        raise FetchRefusal("corrupt-state", "Installed fetch record is corrupt.")
    return data


def _recorded_version(state: dict[str, Any], name: str) -> str | None:
    """Return the saved version for name, failing closed when its record is damaged.

    A record that is present but unusable (not an object, no version, a null or numeric
    version, an unpinnable version string, or a missing/malformed digest) is never
    guessed past: it must not silence the downgrade and reinstall checks, and it must
    not be overwritten as if nothing had been installed.
    """
    if name not in state:
        return None
    record = state[name]
    damaged = f"Installed fetch record for {name} is damaged; refusing to guess its version."
    if not isinstance(record, dict):
        raise FetchRefusal("corrupt-state", damaged)
    version = record.get("version")
    if version is None:
        raise FetchRefusal("corrupt-state", f"Installed fetch record for {name} has no version.")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise FetchRefusal("corrupt-state", damaged)
    digest = record.get("sha256")
    if digest is None:
        raise FetchRefusal("corrupt-state", f"Installed fetch record for {name} has no verified digest.")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest.lower()):
        raise FetchRefusal("corrupt-state", f"Installed fetch record for {name} has a malformed digest.")
    return version


def _reject_stale_install(entry: dict[str, Any], state: dict[str, Any]) -> None:
    """Fail closed on a damaged record, a downgrade or a silent reinstall."""
    name = entry["name"]
    prior = _recorded_version(state, name)
    if prior is None:
        return
    order = compare_versions(entry["version"], prior)
    if order < 0:
        raise FetchRefusal("downgrade", f"Fetch entry {name} would downgrade {prior}.")
    if order == 0:
        raise FetchRefusal("already-installed", f"Fetch entry {name} {entry['version']} is already recorded.")


def record_install(entry: dict[str, Any], digest: str, state_path: str | Path = STATE_PATH) -> dict[str, Any]:
    """Record name/version/hash; refuse downgrades, silent reinstalls and damaged records."""
    if entry.get("delivery_mode") == "download-only":
        raise FetchRefusal("download-only", "A verified download cannot be recorded as an admitted installation.")
    state = _load_state(state_path)
    _reject_stale_install(entry, state)
    state[entry["name"]] = {"version": entry["version"], "sha256": digest}
    path = Path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return state[entry["name"]]


def fetch(name_or_entry: str | dict[str, Any], *, user_confirmed: bool = False,
          manifest: dict[str, Any] | None = None,
          staging_dir: str | Path = STAGING_DIR,
          state_path: str | Path = STATE_PATH,
          opener: Callable[[str], bytes] | None = None,
          run: ArchitectureRun | None = None) -> dict[str, Any]:
    """Download + verify one entry after explicit user confirmation (no install).

    A damaged installed-version record refuses before any license or network access or
    staging. Provenance comes first (sha256, then the release checksum file), then the
    deb architecture guard and the tarball member guard, and only then is any install
    command returned.
    """
    if not user_confirmed:
        raise FetchRefusal("not-confirmed", "Extras pulls are user-initiated only; showing the plan first.")
    if isinstance(name_or_entry, str):
        entries = (manifest or load_manifest())["entries"]
        if name_or_entry not in entries:
            raise FetchRefusal("unknown-entry", f"Unknown fetch entry: {name_or_entry}.")
        entry = validate_entry(entries[name_or_entry])
    else:
        entry = validate_entry(name_or_entry)
    if entry.get("sha256") is None:
        raise FetchRefusal("hash-not-pinned", f"Fetch entry {entry['name']} is not pinned; refusing pull.")
    _reject_stale_install(entry, _load_state(state_path))
    license_body = fetch_license(entry, opener)
    staged: Path | None = None
    try:
        staged = download(entry, staging_dir, opener)
        digest = verify_artifact(staged, entry, opener)
        guard_deb_architecture(entry, staged, run=run)
        guard_tarball_archive(entry, staged)
    except Exception:
        if staged is not None:
            staged.unlink(missing_ok=True)
        raise
    return {
        "name": entry["name"], "version": entry["version"], "plan": plan_pull(entry),
        "delivery_state": "VERIFIED_DOWNLOAD_ONLY" if entry.get("delivery_mode") == "download-only" else "VERIFIED_INSTALL_PLAN",
        "license_text": license_body.decode("utf-8", errors="replace"),
        "staged_path": str(staged), "sha256": digest,
        "install_commands": install_commands(entry, staged),
    }
