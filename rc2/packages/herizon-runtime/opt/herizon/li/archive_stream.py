"""Reusable bounded archive streaming core: the one scanner for compressed tar content.

This is the framing, metadata, budget, container and decompression machinery that FETCH's
tarball guard already relied on, lifted out of the FETCH adapter so a build-side consumer can
use the same scanner instead of growing a second parser. It reads members; it never extracts.
There is no /bin/tar, no interpreter, no installer, no network and no host mutation here, and
nothing here follows a link: a link target is literal metadata that a caller's policy either
accepts or refuses.

What a caller supplies, and what the core guarantees:

* A held regular descriptor (`ArtifactSource`) or a bounded ar-member window inside one, plus
  the parent size and, for a consumer that pins provenance, the parent SHA256. `open()` pins
  identity from `fstat` on the descriptor it holds, `pin()` streams the region hash in fixed
  chunks and refuses before any member is exposed, and `recheck()` compares identity again
  once the walk is finished. No pathname is reopened between verification and use: reads go
  through the pinned descriptor (`pread` for hashing and windows, the buffered handle for the
  container), and a `dup`ed pin descriptor keeps identity checkable even after the handle has
  been closed by its container.
* `ArchiveLimits`, built by the caller from its own trusted ceilings, and validated as finite,
  positive and integral when the walk starts. Every limit that bites here is one of those;
  nothing in this module reads a global ceiling, so a caller cannot inherit someone else's
  policy and this module cannot raise a caller's cap behind its back.
* `ArchivePolicy`, which carries the caller's ceilings, its own refusal class, the subject
  wording its tests already assert, a reason translation table for the artifact-level codes
  this core adds, and the caller's per-member policy as a `validate` callback. Path, prefix,
  link and duplicate rules stay with the caller, because they are the part that differs:
  FETCH resolves against a pinned install prefix and refuses any `..`, while a build-side
  consumer resolves against a declared archive root and accepts a relative link whose lexical
  resolution stays inside it (`contained_relative_paths` is that policy, kept here so a
  consumer does not reimplement it). The core owns everything that must not be reimplemented:
  header framing, PAX/GNU metadata resolution, budgets, decompression and container integrity.

Order of work, for every member: charge the header block, decode it, resolve metadata, charge
the member and its declared payload, run the caller's policy, and only then hand the member
over. A member's unread bytes are drained (bounded, never buffered) before the next header is
read, so an ignored member cannot desynchronize the walk. The walk is complete only when the
terminator, the compressed container's own end and the descriptor identity have all been
verified, and `complete()` refuses to hand a summary to anyone who abandoned the iterator: a
partial walk cannot be labelled verified, so a consumer cannot publish one.
"""

from __future__ import annotations

import bz2
import gzip
import hashlib
import lzma
import os
import posixpath
import re
import stat
import tarfile
import zlib
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Mapping, NoReturn

# --- tar reading conventions ---------------------------------------------------------------
# tarfile's own reading defaults, so header decoding matches what `tar` would install.
ARCHIVE_ENCODING = "utf-8"
ARCHIVE_ERRORS = "surrogateescape"
# The entry types a member policy may accept; everything else is the caller's to refuse.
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
# A sparse entry's payload is not laid out the way regular data is framed here, and `tar` would
# not restore it faithfully from this framing; those headers are refused, not guessed.
ARCHIVE_SPARSE_KEYS = frozenset({
    "GNU.sparse.map", "GNU.sparse.name", "GNU.sparse.offset", "GNU.sparse.numbytes",
    "GNU.sparse.size", "GNU.sparse.realsize", "GNU.sparse.major", "GNU.sparse.minor",
})
# Keywords whose value decides where a member is written or how far the walk must advance.
# GNU tar (1.35, the reader an install argv uses) resolves a keyword repeated in separate
# records by the last record of a scope, lets a member's own extended record beat any global
# record whatever their order, and lets a PAX path beat a GNU long-name record. Inside one
# single record it is not consistent: a global record resolves to its first value while an
# extended record resolves to its last one. Repeats of these keywords inside one record are
# therefore refused as ambiguous rather than guessed at.
ARCHIVE_DECISIVE_PAX_KEYS = frozenset({"path", "linkpath", "size"})
# A damaged container, header or decompressed stream is always a malformed archive: nothing
# here is allowed to reach the caller as an unhandled crash. zlib.error and LZMAError are
# what gzip and xz raise when the bytes stop making sense partway through.
ARCHIVE_STREAM_ERRORS = (tarfile.TarError, OSError, EOFError, ValueError,
                         zlib.error, lzma.LZMAError)
# Container magics, taken from the staged bytes; the file name is never trusted.
ARCHIVE_GZIP_MAGIC = b"\x1f\x8b"
ARCHIVE_BZIP2_MAGIC = b"BZh"
ARCHIVE_XZ_MAGIC = b"\xfd7zXZ\x00"
ARCHIVE_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
# XZ file format 2.2: streams may be separated, or a file end padded, by null bytes, and a
# concatenated-stream decoder must accept any such run whose length is a multiple of four.
# Only the run's length modulo this alignment is ever kept, so padding is validated without
# buffering it.
ARCHIVE_XZ_PADDING_ALIGNMENT = 4
_PAX_RECORD_PREFIX = re.compile(rb"\s*([0-9]{1,12})\s")
_HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_UNSAFE_PATH_CHARS = ("\x00", "\n", "\r")
_DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]")

KIND_REGULAR = "regular"
KIND_DIRECTORY = "directory"
KIND_SYMLINK = "symlink"
KIND_HARDLINK = "hardlink"
# The kinds a build-side consumer is allowed to stage; special files are never staging work.
BUILD_KINDS = (KIND_REGULAR, KIND_DIRECTORY, KIND_SYMLINK)
_KIND_BY_TYPEFLAG = {
    tarfile.REGTYPE: KIND_REGULAR,
    tarfile.AREGTYPE: KIND_REGULAR,
    b"\x00": KIND_REGULAR,
    b"": KIND_REGULAR,
    tarfile.DIRTYPE: KIND_DIRECTORY,
    tarfile.SYMTYPE: KIND_SYMLINK,
    tarfile.LNKTYPE: KIND_HARDLINK,
    tarfile.CHRTYPE: "char-device",
    tarfile.BLKTYPE: "block-device",
    tarfile.FIFOTYPE: "fifo",
    tarfile.CONTTYPE: "contiguous",
}

# --- refusal codes -------------------------------------------------------------------------
# The codes this module raises for itself. A caller's own policy raises its own codes through
# its own exception class; `ArchivePolicy.reason_map` renames these when a caller has already
# published a different vocabulary (FETCH folds every artifact-level code it can reach into
# the `malformed-archive` it has always used for an unreadable artifact).
REASON_MALFORMED = "malformed-archive"
REASON_LIMIT = "archive-limit"
REASON_AMBIGUOUS = "ambiguous-metadata"
REASON_UNSUPPORTED = "unsupported-archive-entry"
REASON_UNREADABLE = "artifact-unreadable"
REASON_SIZE = "artifact-size"
REASON_DIGEST = "artifact-digest"
REASON_IDENTITY = "artifact-identity"
REASON_WINDOW = "artifact-window"
REASON_UNPINNED = "artifact-unpinned"
REASON_INCOMPLETE = "incomplete-walk"
REASON_EXPIRED = "member-content-expired"
REASON_OUT_OF_ROOT = "path-outside-root"
REASON_LINK_OUT_OF_ROOT = "link-outside-root"
REASON_SYMLINK_LOOP = "symlink-loop"
REASON_DUPLICATE = "duplicate-member"


# --- caller-supplied ceilings and refusal vocabulary ---------------------------------------

@dataclass(frozen=True)
class ArchiveLimits:
    """One caller's finite ceilings, handed to the scanner instead of read from a global.

    A caller builds this from the ceilings it owns and has already shipped - FETCH passes a
    snapshot of its own module globals at each call, so a test that lowers one of them lowers
    what the scanner enforces for that call, and a build consumer passes ceilings sized for the
    artifact it was pinned without touching anyone else's. Every field is validated: integral,
    positive and bounded, because a limit that is not finite is not a limit. Nothing here is a
    default that a caller silently inherits: the only two fields with values are chunk sizes
    that allocate, never ceilings.
    """

    max_raw_bytes: int
    max_expanded_bytes: int
    max_members: int
    max_name_bytes: int
    max_entry_metadata_bytes: int
    max_metadata_per_member: int
    max_metadata_bytes: int
    max_pax_fields: int
    max_xz_decoder_memory_bytes: int
    xz_input_chunk: int
    skip_chunk: int
    hash_chunk: int = 1024 * 1024
    content_chunk: int = 64 * 1024

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"ArchiveLimits.{name} must be an int, not {type(value).__name__}.")
            if value <= 0 or value > (1 << 62):
                raise ValueError(f"ArchiveLimits.{name} must be finite and positive, got {value}.")


@dataclass(frozen=True)
class ArchivePolicy:
    """Everything a caller owns about a walk: ceilings, refusal type, wording and member policy.

    `refusal` is the caller's own exception class, constructed as `refusal(reason, message)`, so
    a walk raises exactly the type and vocabulary its caller publishes. `subject` is the noun its
    messages already use ("Tarball for demo-tool"), and `reason_map` renames the artifact-level
    codes this core adds onto codes the caller has always used. `validate` runs once per member,
    after the member and its declared payload have been charged and before the member is handed
    over; it raises the caller's own refusal, and it is the caller's path/prefix/link/duplicate
    rule, which is the part of a policy that legitimately differs between callers.

    `zstd_max_decode_window_bytes` is a trusted BUILD-only opt-in, off (0) by default. While it is
    0 a zstd container is refused exactly as it always was - even when the signed zstandard binding
    happens to be importable, so FETCH and every default walk keep their old behavior. A build-side
    consumer that deliberately wants the bounded zstd framing reader sets it to a finite decoder
    window bound, in bytes and no larger than the reader's own maximum; `detect_container` then
    dispatches to that reader and nothing else changes about the walk.
    """

    limits: ArchiveLimits
    refusal: type
    subject: str = "Archive"
    reason_map: Mapping[str, str] = field(default_factory=dict)
    validate: Callable[["MemberEvent"], None] | None = None
    zstd_max_decode_window_bytes: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.limits, ArchiveLimits):
            raise TypeError("ArchivePolicy.limits must be an ArchiveLimits instance.")
        if not (isinstance(self.refusal, type) and issubclass(self.refusal, BaseException)):
            raise TypeError("ArchivePolicy.refusal must be an exception class.")
        if not isinstance(self.subject, str) or not self.subject:
            raise TypeError("ArchivePolicy.subject must be a non-empty string.")
        if isinstance(self.zstd_max_decode_window_bytes, bool) or not isinstance(
                self.zstd_max_decode_window_bytes, int):
            raise TypeError(
                "ArchivePolicy.zstd_max_decode_window_bytes must be an int.")
        if not 0 <= self.zstd_max_decode_window_bytes <= 128 * 1024 * 1024:
            raise ValueError(
                "ArchivePolicy.zstd_max_decode_window_bytes must be 0 (zstd refused) or a "
                "finite byte bound within 128 MiB.")

    def reason(self, code: str) -> str:
        return self.reason_map.get(code, code)

    def refuse(self, code: str, message: str) -> NoReturn:
        raise self.refusal(self.reason(code), message)

    def refuse_from(self, code: str, message: str, cause: BaseException | None) -> NoReturn:
        """Refuse with the cause chained in, the way a `raise ... from ...` would.

        A separate call exists because a refusal is a call, not a statement: `raise` is the only
        thing that can carry a cause, and the scanner needs the damaged stream that produced the
        refusal to stay visible in the traceback.
        """
        raise self.refusal(self.reason(code), message) from cause

    def check(self, error: BaseException) -> None:
        """Re-raise a refusal this policy already issued, unchanged.

        `ARCHIVE_STREAM_ERRORS` includes `ValueError`, and a caller's refusal is usually one, so
        a bounded read that trips over a refusal that is already the honest answer must not
        relabel it as "truncated or corrupt".
        """
        if isinstance(error, self.refusal):
            raise error


# --- bounded framing primitives --------------------------------------------------------------

def _blocks(policy: ArchivePolicy, size: int, label: str) -> int:
    """Round a declared length up to whole tar blocks, refusing an unusable claim."""
    if size < 0:
        policy.refuse(REASON_MALFORMED,
                      f"{policy.subject} declares a negative size for its {label}.")
    blocks, remainder = divmod(size, tarfile.BLOCKSIZE)
    return (blocks + 1) * tarfile.BLOCKSIZE if remainder else blocks * tarfile.BLOCKSIZE


def _read(policy: ArchivePolicy, stream: Any, count: int) -> bytes:
    """Read up to `count` decompressed bytes and return them; the caller charged them first.

    `count` is never larger than one bounded record, so this is the only place where the scanner
    allocates more than a header block, and it allocates exactly what a budget approved. A
    member's payload is drained here only in bounded steps, never as a whole.
    """
    buf = bytearray()
    while len(buf) < count:
        try:
            chunk = stream.read(count - len(buf))
        except policy.refusal:
            raise  # a refusal the container itself raised is already the honest answer
        except ARCHIVE_STREAM_ERRORS as exc:
            policy.check(exc)
            policy.refuse_from(REASON_MALFORMED, f"{policy.subject} is truncated or corrupt.", exc)
        if not chunk:
            break
        buf += chunk
    return bytes(buf)


def _read_record(policy: ArchivePolicy, stream: Any, extent: int, label: str) -> bytes:
    """Read a whole metadata record whose extent the budget has already approved."""
    record = _read(policy, stream, extent)
    if len(record) != extent:
        policy.refuse(REASON_MALFORMED, f"{policy.subject} cuts its {label} short.")
    return record


def _drain(policy: ArchivePolicy, stream: Any, count: int) -> None:
    """Move past `count` payload bytes without holding them."""
    if count <= 0:
        return
    try:
        if stream.seekable():
            stream.seek(stream.tell() + count)
            return
    except ARCHIVE_STREAM_ERRORS as exc:
        policy.check(exc)
        pass  # fall back to discarding, one bounded chunk at a time
    remaining = count
    while remaining:
        try:
            chunk = stream.read(min(policy.limits.skip_chunk, remaining))
        except policy.refusal:
            raise  # the container's own refusal outranks a re-labelled one
        except ARCHIVE_STREAM_ERRORS as exc:
            policy.check(exc)
            policy.refuse_from(REASON_MALFORMED, f"{policy.subject} is truncated or corrupt.", exc)
        if not chunk:
            break
        remaining -= len(chunk)


class Budget:
    """Charges bounded decompressed inspection work before the scanner touches the bytes.

    Every charge is computed from the 512-byte header block that declares the extent which
    follows it, so an oversized PAX/GNU metadata record or a huge declared payload is refused
    before a single byte of that extent is read or skipped. This is where a caller's ceilings
    bite; there is no second, post-parse check behind it.
    """

    def __init__(self, policy: ArchivePolicy):
        self.policy = policy
        self.limits = policy.limits
        self.members = 0
        self.header_blocks = 0
        self.metadata_bytes = 0
        self.declared = 0
        self.inspected = 0

    def charge_work(self, count: int, what: str) -> None:
        self.inspected += count
        if self.inspected > self.limits.max_expanded_bytes:
            self.policy.refuse(
                REASON_LIMIT,
                f"{self.policy.subject} needs more than {self.limits.max_expanded_bytes} "
                f"bytes of decompressed {what} to inspect.")

    def charge_header(self) -> None:
        """Charge one header block: every record in the archive costs its block to inspect."""
        self.header_blocks += 1
        self.charge_work(tarfile.BLOCKSIZE, "header bytes")

    def charge_member(self) -> None:
        self.members += 1
        if self.members > self.limits.max_members:
            self.policy.refuse(
                REASON_LIMIT,
                f"{self.policy.subject} declares more than {self.limits.max_members} members.")

    def charge_payload(self, size: int) -> None:
        """Charge the payload a member declares, the way the expansion ceiling always has."""
        count = max(size, 0)
        self.declared += count
        if self.declared > self.limits.max_expanded_bytes:
            self.policy.refuse(
                REASON_LIMIT,
                f"{self.policy.subject} declares more than {self.limits.max_expanded_bytes} "
                "bytes to expand.")
        self.charge_work(count, "payload bytes")

    def charge_metadata(self, extent: int, label: str, chain: int) -> None:
        """Approve a metadata record: per entry, per member chain, aggregate, then work."""
        if extent > self.limits.max_entry_metadata_bytes:
            self.policy.refuse(
                REASON_LIMIT,
                f"{self.policy.subject} declares a {label} of {extent} bytes, over the "
                f"{self.limits.max_entry_metadata_bytes} byte per-entry metadata limit.")
        if chain > self.limits.max_metadata_per_member:
            self.policy.refuse(
                REASON_LIMIT,
                f"{self.policy.subject} chains more than {self.limits.max_metadata_per_member} "
                "metadata headers in front of one member.")
        self.metadata_bytes += extent
        if self.metadata_bytes > self.limits.max_metadata_bytes:
            self.policy.refuse(
                REASON_LIMIT,
                f"{self.policy.subject} carries more than {self.limits.max_metadata_bytes} "
                "bytes of archive metadata.")
        self.charge_work(extent, "metadata bytes")


# --- metadata resolution, exactly as the GNU tar reader resolves it -------------------------

def _text(raw: bytes) -> str:
    """Decode a metadata field the way tarfile does: strict utf-8, else surrogateescape."""
    try:
        return raw.decode("utf-8", "strict")
    except UnicodeDecodeError:
        return raw.decode(ARCHIVE_ENCODING, ARCHIVE_ERRORS)


def _pax_fields(policy: ArchivePolicy, record: bytes, label: str) -> dict[str, str]:
    """Split a PAX header record into fields, refusing one that is not framed as one.

    Repeats of a keyword across separate records are the walker's business (it resolves them
    the way GNU tar does); repeats inside this one record are refused when they name the path,
    link target or size, because GNU tar honours the first such value in a global record and the
    last one in an extended record, and no reader should guess which the installed tar will
    apply.
    """
    fields: dict[str, str] = {}
    position = 0
    while position < len(record) and record[position] != 0x00:
        match = _PAX_RECORD_PREFIX.match(record, position)
        if match is None:
            policy.refuse(REASON_MALFORMED, f"{policy.subject} has a malformed PAX header.")
        length = int(match.group(1))
        if length < 5 or position + length > len(record):
            policy.refuse(REASON_MALFORMED, f"{policy.subject} has a malformed PAX header.")
        last = match.start(1) + length - 1
        keyword, equals, value = record[match.end(1) + 1:last].partition(b"=")
        if not keyword or equals != b"=" or record[last] != 0x0A:
            policy.refuse(REASON_MALFORMED, f"{policy.subject} has a malformed PAX header.")
        key = _text(keyword)
        if key in fields and key in ARCHIVE_DECISIVE_PAX_KEYS:
            policy.refuse(
                REASON_AMBIGUOUS,
                f"{policy.subject} declares {key!r} twice in one {label}; its GNU tar "
                "reader would resolve that differently for a global and an extended "
                "record, so it is refused instead of guessed.")
        fields[key] = _text(value)
        if len(fields) > policy.limits.max_pax_fields:
            policy.refuse(
                REASON_LIMIT,
                f"{policy.subject} declares a PAX header with more than "
                f"{policy.limits.max_pax_fields} fields.")
        position += length
    if ARCHIVE_SPARSE_KEYS & fields.keys():
        policy.refuse(
            REASON_UNSUPPORTED,
            f"{policy.subject} declares a sparse entry, which this scanner cannot inspect.")
    return fields


def _long_value(record: bytes) -> str:
    """Read the one path a GNU long-name or long-link record carries, as tar decodes it."""
    return tarfile.nts(record, ARCHIVE_ENCODING, ARCHIVE_ERRORS)


def _pax_size(policy: ArchivePolicy, value: str) -> int:
    """Read a PAX size override the way tar does: a non-negative decimal byte count."""
    try:
        size = int(value, 10)
    except ValueError:
        policy.refuse_from(
            REASON_MALFORMED,
            f"{policy.subject} declares an unusable size in its PAX header.", None)
    if size < 0:
        policy.refuse(
            REASON_MALFORMED,
            f"{policy.subject} declares a negative size in its PAX header.")
    return size


def _apply_metadata(policy: ArchivePolicy, member: tarfile.TarInfo, fields: dict[str, str]) -> None:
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
        member.size = _pax_size(policy, size)
    member.pax_headers = dict(fields)


def _header(policy: ArchivePolicy, block: bytes) -> tarfile.TarInfo:
    """Decode one header block; tarfile reads no archive stream, only this 512-byte block."""
    try:
        return tarfile.TarInfo.frombuf(block, ARCHIVE_ENCODING, ARCHIVE_ERRORS)
    except ARCHIVE_STREAM_ERRORS as exc:
        policy.check(exc)
        policy.refuse_from(
            REASON_MALFORMED,
            f"{policy.subject} has a damaged or unreadable member header.", exc)


def typeflag(member: tarfile.TarInfo) -> bytes:
    flag = member.type
    if isinstance(flag, str):
        flag = flag.encode("utf-8", "surrogatepass")
    if flag in (b"", tarfile.AREGTYPE):
        return tarfile.REGTYPE
    return flag[:1]


def kind_of(flag: bytes) -> str:
    return _KIND_BY_TYPEFLAG.get(flag, "unknown")


# Which walk counter an accepted kind belongs to.
_KIND_BUCKET = {
    KIND_REGULAR: KIND_REGULAR,
    KIND_DIRECTORY: KIND_DIRECTORY,
    KIND_SYMLINK: KIND_SYMLINK,
    KIND_HARDLINK: KIND_HARDLINK,
}


# --- containers ------------------------------------------------------------------------------

class XzBoundedStream:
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

    def __init__(self, handle: Any, name: str, *, policy: ArchivePolicy):
        self._handle = handle
        self._name = name
        self._policy = policy
        self._subject = policy.subject
        self._limits = policy.limits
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
        refusal = self._policy.refusal(
            self._policy.reason(REASON_MALFORMED), f"{self._subject} {message}.")
        if exc is not None:
            raise refusal from exc
        raise refusal

    def _refill(self) -> None:
        """Take one bounded chunk of container bytes, refusing a stream that stops early."""
        try:
            chunk = self._handle.read(self._limits.xz_input_chunk)
        except ARCHIVE_STREAM_ERRORS as exc:
            self._policy.check(exc)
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
        alignment = ARCHIVE_XZ_PADDING_ALIGNMENT
        while True:
            nulls = len(self._input) - len(self._input.lstrip(b"\0"))
            if nulls:
                self._padding_mod = (self._padding_mod + nulls) % alignment
                self._input = self._input[nulls:]
            if self._input:
                if self._padding_mod:
                    self._malformed("has stream padding that is not a multiple of "
                                    f"{alignment} bytes")
                self._padding_mod = 0
                return
            self._refill()  # one bounded chunk; a decoder-less refill at EOF returns quietly
            if not self._input:
                if self._padding_mod:
                    self._malformed("has stream padding that is not a multiple of "
                                    f"{alignment} bytes")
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
                format=lzma.FORMAT_XZ, memlimit=self._limits.max_xz_decoder_memory_bytes)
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
                raise self._policy.refusal(
                    self._policy.reason(REASON_LIMIT),
                    f"{self._subject} declares an xz stream needing more than "
                    f"{self._limits.max_xz_decoder_memory_bytes} bytes of decoder memory: "
                    f"{message}.",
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
        chunk = self._limits.xz_input_chunk
        want = chunk if size is None or size < 0 else min(int(size), chunk)
        while len(self._decoded) < want and not self._done:
            self._decode_more(want - len(self._decoded))
        if not self._decoded:
            return b""
        take = bytes(self._decoded[:want])
        del self._decoded[:len(take)]
        return take


def detect_container(policy: ArchivePolicy, handle: Any) -> tuple[Any, str]:
    """Return a stream over the archive's own bytes and the container it names.

    The container is chosen here, from the bytes, and the scanner is the only reader of the
    decompressed stream: nothing is handed to a parser that has not already been charged against
    the inspection budgets. gzip and bzip2 are the containers this interpreter decompresses
    as-is, and xz gets the bounded reader above, because its decoder memory is a property of a
    header too short for any size budget to bound; a zstd tarball is refused honestly rather
    than guessed at from its name, unless this caller's policy has explicitly opted into the
    bounded zstd framing reader with a finite decoder window bound (`ArchivePolicy
    .zstd_max_decode_window_bytes`), which is a trusted BUILD-side decision and never a default.
    """
    try:
        magic = handle.read(6)
        if handle.seekable():
            handle.seek(0)
        elif magic:
            handle = PrefixedStream(magic, handle)
    except OSError as exc:
        policy.check(exc)
        policy.refuse_from(REASON_UNREADABLE,
            f"{policy.subject} cannot be read for inspection.", exc)
    if magic.startswith(ARCHIVE_ZSTD_MAGIC):
        if policy.zstd_max_decode_window_bytes > 0:
            # Trusted BUILD-only opt-in: a finite decoder window was declared, so hand the rewind
            # (or replay-prefixed) handle to the bounded framing reader beneath this same scanner.
            # The reader owns decoder memory and the compressed end; the scanner still owns every
            # member, header and expansion budget, and reads the decompressed bytes alone.
            from . import archive_zstandard
            return (
                archive_zstandard.ZstdBoundedStream(
                    handle, policy.subject, policy=policy,
                    max_window_bytes=policy.zstd_max_decode_window_bytes),
                "zstd",
            )
        policy.refuse(
            REASON_MALFORMED,
            f"{policy.subject} is zstd-compressed, which this interpreter cannot inspect.")
    try:
        if magic.startswith(ARCHIVE_GZIP_MAGIC):
            return gzip.GzipFile(fileobj=handle), "gzip"
        if magic.startswith(ARCHIVE_BZIP2_MAGIC):
            return bz2.BZ2File(handle), "bzip2"
        if magic.startswith(ARCHIVE_XZ_MAGIC):
            return XzBoundedStream(handle, policy.subject, policy=policy), "xz"
    except ARCHIVE_STREAM_ERRORS as exc:
        policy.check(exc)
        policy.refuse_from(REASON_MALFORMED, f"{policy.subject} holds no readable tar archive.", exc)
    return handle, "tar"


# --- the held descriptor ---------------------------------------------------------------------

@dataclass(frozen=True)
class ArtifactIdentity:
    """What `fstat` said about the descriptor when it was taken: the thing rechecked at the end."""

    dev: int
    ino: int
    mode: int
    size: int
    uid: int
    gid: int
    mtime_ns: int

    @classmethod
    def of(cls, st: os.stat_result) -> "ArtifactIdentity":
        return cls(dev=st.st_dev, ino=st.st_ino, mode=st.st_mode, size=st.st_size,
                   uid=st.st_uid, gid=st.st_gid, mtime_ns=st.st_mtime_ns)

    def difference(self, other: "ArtifactIdentity") -> str:
        # `mtime_ns` is recorded for the report but deliberately not compared: on at least one
        # filesystem this runs on (tmpfs, measured here) an in-place write leaves `st_mtime_ns`
        # untouched while the bytes change, so a timestamp is not the invariant. What is
        # invariant is the inode itself - device, number, type, permissions, ownership and the
        # declared length - and a caller that needs content-level proof asks for `recheck_content`
        # or `reverify_content`, which re-hashes the region in bounded chunks.
        names = ("dev", "ino", "mode", "size", "uid", "gid")
        changed = [f"{name} {getattr(self, name)}->{getattr(other, name)}"
                   for name in names if getattr(self, name) != getattr(other, name)]
        return ", ".join(changed)


class PrefixedStream:
    """A readable, non-seekable reader that hands back `prefix` first, then the source.

    The container probe has to look at the first six bytes before it knows what it is looking
    at. A descriptor that can rewind (a whole artifact's buffered handle) just seeks back; a
    bounded window must not, because a decompressor rewinds it with *decompressed* offsets while
    its own positions are window-relative - which is exactly how a gzip member inside an ar window
    ended up being re-read from the middle of its own deflate data. So the probe's bytes are
    chained back in front of the window instead, and everything downstream sees a stream that
    honestly says it cannot seek.
    """

    def __init__(self, prefix: bytes, stream: Any):
        self._prefix = prefix
        self._stream = stream

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def read(self, size: int = -1) -> bytes:
        if self._prefix:
            if size is None or size < 0:
                take, self._prefix = self._prefix, b""
                return take + self._stream.read()
            if size <= len(self._prefix):
                take, self._prefix = self._prefix[:size], self._prefix[size:]
                return take
            take, self._prefix = self._prefix, b""
            return take + self._stream.read(size - len(take))
        return self._stream.read(size)

    def close(self) -> None:
        # A prefix is not an owner either: the window or descriptor behind it stays open.
        self._prefix = b""


class WindowStream:
    """A bounded, non-seekable view of `[start, start + length)` inside a pinned descriptor.

    This is how an ar member (a Debian `data.tar.*` inside an `ar` container, for example) is
    read without ever handing the surrounding file to a parser: every read is a `pread` at the
    window's own offset, so the window cannot be widened, cannot disturb the parent's descriptor
    position, and never returns more than one bounded chunk at a call. The ar framing itself stays
    with the container caller that knows it.

    `seek` is available for a caller that wants to re-read the window from the start, and it
    refuses anything that would leave the window; `seekable()` says False on purpose, so no
    decompressor treats these window-relative positions as its own rewind map.
    """

    def __init__(self, source: "ArtifactSource"):
        self._source = source
        self._pos = 0
        self._closed = False

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def tell(self) -> int:
        self._check_open()
        return self._pos

    def seek(self, offset: int, whence: int = 0) -> int:
        self._check_open()
        start, length = self._source.window
        if whence == 0:
            target = int(offset)
        elif whence == 1:
            target = self._pos + int(offset)
        elif whence == 2:
            target = length + int(offset)
        else:
            self._source.policy.refuse(
                REASON_WINDOW,
                f"{self._source.policy.subject} window seek whence {whence} is not usable.")
        if target < 0 or target > length:
            self._source.policy.refuse(
                REASON_WINDOW,
                f"{self._source.policy.subject} window seek to {target} leaves the "
                f"{length} byte member window at offset {start}.")
        self._pos = target
        return target

    def read(self, size: int = -1) -> bytes:
        self._check_open()
        piece = self._source.pread(self._pos, size)
        self._pos += len(piece)  # a cursor that never moved would serve the same bytes forever
        return piece

    def close(self) -> None:
        # The window is a view, not an owner: closing it must not close the pinned parent.
        self._closed = True

    def _check_open(self) -> None:
        if self._closed:
            self._source.policy.refuse(
                REASON_WINDOW, f"{self._source.policy.subject} window was closed.")


class ArtifactSource:
    """A held regular descriptor, optionally narrowed to one bounded member window.

    `open()` takes the descriptor once and never reopens a pathname: identity comes from
    `fstat` on the descriptor that is held, the file must be a regular file, and a second
    `dup`ed descriptor is kept purely so identity can be rechecked after the container has
    closed the reading handle. `pin()` is what turns "a file I can read" into "the artifact I
    was promised": the declared size is compared with the measured one, the region is hashed by
    streaming `pread` in fixed chunks, and the digest is compared - all before any member is
    exposed. `recheck()` is the other half: if the inode behind the walk changed shape, size,
    type or timestamps, the walk was of something else and says so instead of reporting success.
    """

    def __init__(self, *, policy: ArchivePolicy, handle: Any, pin_fd: int,
                 identity: ArtifactIdentity, window: tuple[int, int] | None = None):
        self.policy = policy
        self._handle = handle
        self._pin_fd = pin_fd
        self._identity = identity
        self._window = window
        self._digest: str | None = None
        self._pinned = False
        self._attested = False
        self._closed = False

    @classmethod
    def open(cls, target: Any, policy: ArchivePolicy,
             *, window: tuple[int, int] | None = None) -> "ArtifactSource":
        if isinstance(target, int):
            try:
                opened = os.dup(target)
            except OSError as exc:
                policy.check(exc)
                policy.refuse_from(REASON_UNREADABLE,
                    f"{policy.subject} cannot be read for inspection.", exc)
        else:
            try:
                flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
                opened = os.open(os.fspath(target), flags)
            except OSError as exc:
                policy.check(exc)
                policy.refuse_from(REASON_UNREADABLE,
                    f"{policy.subject} cannot be read for inspection.", exc)
        try:
            pin_fd = os.dup(opened)
            handle = os.fdopen(opened, "rb")
            opened = -1
            st = os.fstat(pin_fd)
        except OSError as exc:
            if opened >= 0:
                os.close(opened)
            policy.check(exc)
            policy.refuse_from(REASON_UNREADABLE,
                f"{policy.subject} cannot be read for inspection.", exc)
        if not stat.S_ISREG(st.st_mode):
            os.close(pin_fd)
            handle.close()
            policy.refuse(
                REASON_UNREADABLE,
                f"{policy.subject} is not a regular file (mode {oct(st.st_mode)}).")
        identity = ArtifactIdentity.of(st)
        narrowed: tuple[int, int] | None = None
        if window is not None:
            start, length = int(window[0]), int(window[1])
            if start < 0 or length <= 0:
                handle.close()
                os.close(pin_fd)
                policy.refuse(
                    REASON_WINDOW,
                    f"{policy.subject} window {start}+{length} is not a bounded member window.")
            if start + length > identity.size:
                handle.close()
                os.close(pin_fd)
                policy.refuse(
                    REASON_WINDOW,
                    f"{policy.subject} window {start}+{length} is outside the "
                    f"{identity.size} byte artifact.")
            narrowed = (start, length)
        return cls(policy=policy, handle=handle, pin_fd=pin_fd, identity=identity, window=narrowed)

    # --- identity --------------------------------------------------------------------------
    @property
    def identity(self) -> ArtifactIdentity:
        return self._identity

    @property
    def window(self) -> tuple[int, int] | None:
        return self._window

    @property
    def region_bytes(self) -> int:
        return self._window[1] if self._window else self._identity.size

    @property
    def digest(self) -> str | None:
        return self._digest

    @property
    def pinned(self) -> bool:
        return self._pinned

    @property
    def attested(self) -> bool:
        return self._attested

    def measure(self) -> int:
        """Bound the region the way the caller's raw ceiling does, before any byte is parsed."""
        region = self.region_bytes
        if region > self.policy.limits.max_raw_bytes:
            self.close()
            self.policy.refuse(
                REASON_LIMIT,
                f"{self.policy.subject} is larger than the {self.policy.limits.max_raw_bytes} "
                "byte inspection limit.")
        return region

    def pread(self, offset: int, size: int, *, cap: int | None = None) -> bytes:
        """Read at most one bounded chunk at `offset` inside the window, without moving the parent."""
        limit = cap or self.policy.limits.skip_chunk
        start, length = (self._window if self._window else (0, self._identity.size))
        if offset >= length:
            return b""
        want = length - offset if size is None or size < 0 else min(int(size), length - offset)
        want = min(want, limit)
        if want <= 0:
            return b""
        try:
            return os.pread(self._pin_fd, want, start + offset)
        except OSError as exc:
            self.policy.check(exc)
            self.policy.refuse_from(REASON_UNREADABLE,
                f"{self.policy.subject} cannot be read for inspection.", exc)

    def attest(self, *, verified_sha256: str | None = None) -> None:
        """Record that this artifact's digest and size were verified before it got here.

        A caller that already hashed the bytes it is holding (FETCH's pull flow hashes the staged
        artifact before its guard runs, and does not re-hash inside it) says so here instead of
        making the scanner read the artifact twice. What this does not buy is a pass: the
        descriptor identity is still pinned on open and rechecked when the walk ends, so an
        artifact swapped underneath a walk is still refused.
        """
        self.measure()
        if verified_sha256 is not None and not _HEX_SHA256.fullmatch(verified_sha256.lower()):
            self.policy.refuse(
                REASON_DIGEST, f"{self.policy.subject} was attested with a malformed digest.")
        self._digest = verified_sha256
        self._pinned = True
        self._attested = True

    def pin(self, *, expected_sha256: str | None = None, expected_bytes: int | None = None) -> str:
        """Verify declared size and digest by streaming, before content is exposed."""
        region = self.measure()
        if expected_bytes is not None and int(expected_bytes) != region:
            self.policy.refuse(
                REASON_SIZE,
                f"{self.policy.subject} is {region} bytes, not the {int(expected_bytes)} "
                "bytes it was pinned to.")
        digest = self.hash_region()
        if expected_sha256 is not None and digest != expected_sha256.lower():
            # A refused pin must not leave a source that looks verified to the next call: the
            # digest is only recorded once it matched what the caller was promised.
            self.policy.refuse(
                REASON_DIGEST,
                f"{self.policy.subject} hashes to {digest}, not the pinned {expected_sha256}.")
        self._digest = digest
        self._pinned = True
        return digest

    def hash_region(self) -> str:
        """SHA256 the whole region in fixed chunks, through the pinned descriptor only."""
        hasher = hashlib.sha256()
        chunk = self.policy.limits.hash_chunk
        region = self.region_bytes
        offset = 0
        while offset < region:
            piece = self.pread(offset, chunk, cap=chunk)
            if not piece:
                self.policy.refuse(
                    REASON_IDENTITY,
                    f"{self.policy.subject} ended at {offset} bytes of the {region} it declared.")
            hasher.update(piece)
            offset += len(piece)
        self.recheck()
        return hasher.hexdigest()

    def recheck(self) -> ArtifactIdentity:
        """Compare the held descriptor against the identity captured when it was taken."""
        try:
            st = os.fstat(self._pin_fd)
        except OSError as exc:
            self.policy.check(exc)
            self.policy.refuse_from(
                REASON_IDENTITY, f"{self.policy.subject} descriptor is no longer readable.", exc)
        now = ArtifactIdentity.of(st)
        difference = self._identity.difference(now)
        if difference:
            self.policy.refuse(
                REASON_IDENTITY,
                f"{self.policy.subject} changed underneath the walk: {difference}.")
        return now

    def recheck_content(self) -> str:
        """Re-hash the region and compare it with the digest this source was pinned to.

        This is the content-level half of the completion check, and it costs a second pass over
        the artifact, so it is opt-in (`open_archive(..., reverify_content=True)`). Only a source
        that was pinned by hashing has a digest to compare against; an attested source can measure
        a fresh one but cannot claim it matches a digest it never read.
        """
        if self._digest is None:
            self.policy.refuse(
                REASON_UNPINNED,
                f"{self.policy.subject} was never hashed, so its content cannot be reverified.")
        digest = self.hash_region()
        if digest != self._digest:
            self.policy.refuse(
                REASON_IDENTITY,
                f"{self.policy.subject} content changed underneath the walk: it now hashes to "
                f"{digest}, not the pinned {self._digest}.")
        return digest

    def container_stream(self) -> Any:
        return WindowStream(self) if self._window else self._handle

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._handle.close()
        except ARCHIVE_STREAM_ERRORS:
            pass
        try:
            os.close(self._pin_fd)
        except OSError:
            pass


# --- member events and the walk ---------------------------------------------------------------

class MemberContent:
    """A synchronous, bounded reader over one member's payload.

    The bytes are served straight from the decompressed stream: nothing here buffers a member,
    `read` hands back at most one chunk and never more than the member declares, and the reader
    stops existing as soon as the walk moves on. Serving after the walk advanced would hand out
    the next member's bytes, so it is refused instead.
    """

    __slots__ = ("_walk", "_event", "_closed")

    def __init__(self, walk: "ArchiveWalk", event: "MemberEvent"):
        self._walk = walk
        self._event = event
        self._closed = False

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    @property
    def exhausted(self) -> bool:
        return self._event._served >= self._event.size

    def read(self, size: int = -1) -> bytes:
        if self._closed:
            return b""
        return self._walk._serve(self._event, size)

    def chunks(self) -> Iterator[bytes]:
        """Yield the member's remaining payload one bounded chunk at a time."""
        while True:
            piece = self.read()
            if not piece:
                return
            yield piece

    def close(self) -> None:
        """Give the rest of the member back; the walk drains it before the next header."""
        self._closed = True


class MemberEvent:
    """One validated member: immutable metadata, plus its content on request.

    `path`, `kind`, `mode`, `size` and `link_target` are the metadata the walk resolved (PAX or
    GNU overrides already applied) and never change afterwards; `link_target` is literal text
    from the archive and this module never resolves it against the filesystem. `data()` is the
    only way to reach payload bytes, and it is only callable while this member is the one the
    walk is holding.
    """

    __slots__ = ("_header", "_path", "_kind", "_mode", "_size", "_link_target",
                 "_extent", "_walk", "_served")

    def __init__(self, *, walk: "ArchiveWalk", header: tarfile.TarInfo, path: str, kind: str,
                 mode: int, size: int, link_target: str | None, extent: int):
        self._walk = walk
        self._header = header
        self._path = path
        self._kind = kind
        self._mode = mode
        self._size = size
        self._link_target = link_target
        self._extent = extent
        self._served = 0

    def __repr__(self) -> str:
        return (f"MemberEvent(path={self._path!r}, kind={self._kind!r}, mode={oct(self._mode)}, "
                f"size={self._size}, link_target={self._link_target!r})")

    @property
    def path(self) -> str:
        return self._path

    @property
    def kind(self) -> str:
        return self._kind

    @property
    def mode(self) -> int:
        return self._mode

    @property
    def size(self) -> int:
        return self._size

    @property
    def link_target(self) -> str | None:
        return self._link_target

    @property
    def header(self) -> tarfile.TarInfo:
        """The decoded header, shared with the walk: read it, do not rewrite it."""
        return self._header

    def data(self) -> MemberContent | None:
        """Return a bounded reader over this member's payload, or None if it has none.

        An empty regular file still gets a reader, so a staging consumer can treat every
        `regular` event the same way: its `read` simply returns nothing.
        """
        if self._kind != KIND_REGULAR:
            return None
        return MemberContent(self._walk, self)

    def as_event_mapping(self) -> dict[str, Any]:
        """The mapping a staging consumer yields: path, kind, mode, size, link_target, data."""
        return {
            "path": self._path, "kind": self._kind, "mode": self._mode, "size": self._size,
            "link_target": self._link_target, "data": self.data,
        }


@dataclass(frozen=True)
class WalkSummary:
    """What a completed walk measured. Only a completed walk can produce one of these."""

    container: str
    members: int
    header_blocks: int
    regular_files: int
    directories: int
    symlinks: int
    hardlinks: int
    other_kinds: int
    declared_bytes: int
    served_bytes: int
    metadata_bytes: int
    inspected_bytes: int
    raw_bytes: int | None
    sha256: str | None
    attested: bool
    completed: bool


class ArchiveWalk:
    """The one tar walk: framing, metadata, budgets, container integrity and member events.

    `members()` yields events in archive order under the caller's ceilings and the caller's
    member policy. Each member's unread bytes are drained (bounded, never buffered) before the
    next header is read, so ignoring a member cannot desynchronize the walk. Reaching the end of
    the iterator is what proves the archive: tar's pair of zero blocks, the compressed
    container's own end (gzip's CRC and length, bzip2's block CRC, xz's block check and index)
    and, for an `ArtifactSource`, the descriptor identity again. `complete()` refuses until then,
    so an abandoned iterator cannot be reported as verified.
    """

    def __init__(self, policy: ArchivePolicy, stream: Any, *, container: str = "tar",
                 source: ArtifactSource | None = None, inner: Any = None,
                 reverify_content: bool = False):
        self._policy = policy
        self._stream = stream
        self._container = container
        self._source = source
        self._inner = inner if inner is not None else stream
        self._reverify_content = bool(reverify_content)
        self._budget = Budget(policy)
        self._current: MemberEvent | None = None
        self._started = False
        self._summary: WalkSummary | None = None
        self._closed = False
        self._served_bytes = 0
        self._kinds = {KIND_REGULAR: 0, KIND_DIRECTORY: 0, KIND_SYMLINK: 0, KIND_HARDLINK: 0,
                       "other": 0}

    def members(self) -> Iterator[MemberEvent]:
        if self._started:
            self._policy.refuse(
                REASON_INCOMPLETE,
                f"{self._policy.subject} walk was already started; open a new one.")
        self._started = True
        return self._walk()

    def complete(self) -> WalkSummary:
        if self._summary is None:
            self._policy.refuse(
                REASON_INCOMPLETE,
                f"{self._policy.subject} was not walked to its end; a partial walk cannot be "
                "reported as verified or published.")
        return self._summary

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._stream is not self._inner:
            try:
                self._stream.close()
            except ARCHIVE_STREAM_ERRORS:
                # The checked close is part of a completed walk; a close that fails out here
                # only means a refusal was already on its way, and must not replace it.
                pass
        if self._source is not None:
            self._source.close()
        else:
            try:
                self._inner.close()
            except ARCHIVE_STREAM_ERRORS:
                pass

    # --- internals -------------------------------------------------------------------------
    def _serve(self, event: MemberEvent, size: int) -> bytes:
        policy = self._policy
        if self._current is not event:
            policy.refuse(
                REASON_EXPIRED,
                f"{policy.subject} member {event.path!r} content was asked for after the walk "
                "moved on; consume or release a member before advancing.")
        room = event.size - event._served
        if room <= 0:
            return b""
        want = room if size is None or size < 0 else min(int(size), room)
        want = min(want, policy.limits.content_chunk)
        if want <= 0:
            return b""
        piece = _read(policy, self._stream, want)
        if len(piece) != want:
            policy.refuse(REASON_MALFORMED, f"{policy.subject} is truncated or corrupt.")
        event._served += len(piece)
        self._served_bytes += len(piece)
        return piece

    def _terminator(self) -> None:
        """Require the terminating zero blocks tar stops at, so a cut-off tail is not a clean pass.

        The scanner consumes the first zero block and reports the end of the archive; the second
        block is what GNU tar insists on before it will extract anything.
        """
        policy = self._policy
        tail = _read(policy, self._stream, tarfile.BLOCKSIZE)
        if len(tail) != tarfile.BLOCKSIZE or any(byte for byte in tail):
            policy.refuse(
                REASON_MALFORMED,
                f"{policy.subject} does not end with its full pair of zero blocks.")

    def _container_end(self) -> None:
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
        policy = self._policy
        stream = self._stream
        while True:
            try:
                chunk = stream.read(policy.limits.skip_chunk)
            except policy.refusal:
                raise  # a bounded decoder already said why this container is unusable
            except ARCHIVE_STREAM_ERRORS as exc:
                policy.check(exc)
                policy.refuse_from(
                    REASON_MALFORMED,
                    f"{policy.subject} stops inside its compressed stream.", exc)
            if not chunk:
                break
            self._budget.charge_work(len(chunk), "container trailer bytes")
        try:
            stream.close()
        except ARCHIVE_STREAM_ERRORS as exc:
            policy.check(exc)
            policy.refuse_from(
                REASON_MALFORMED, f"{policy.subject} has a damaged compressed-stream trailer.", exc)

    def _finish(self) -> None:
        policy = self._policy
        self._container_end()
        attested = False
        raw_bytes: int | None = None
        digest: str | None = None
        if self._source is not None:
            self._source.recheck()
            if self._reverify_content:
                self._source.recheck_content()
            raw_bytes = self._source.region_bytes
            digest = self._source.digest
            attested = self._source.attested
        self._summary = WalkSummary(
            container=self._container,
            members=self._budget.members,
            header_blocks=self._budget.header_blocks,
            regular_files=self._kinds[KIND_REGULAR],
            directories=self._kinds[KIND_DIRECTORY],
            symlinks=self._kinds[KIND_SYMLINK],
            hardlinks=self._kinds[KIND_HARDLINK],
            other_kinds=self._kinds["other"],
            declared_bytes=self._budget.declared,
            served_bytes=self._served_bytes,
            metadata_bytes=self._budget.metadata_bytes,
            inspected_bytes=self._budget.inspected,
            raw_bytes=raw_bytes,
            sha256=digest,
            attested=attested,
            completed=True,
        )

    def _walk(self) -> Iterator[MemberEvent]:
        policy = self._policy
        budget = self._budget
        stream = self._stream
        global_fields: dict[str, str] = {}
        extended_fields: dict[str, str] = {}
        long_fields: dict[str, str] = {}
        chain = 0
        while True:
            block = _read(policy, stream, tarfile.BLOCKSIZE)
            if len(block) != tarfile.BLOCKSIZE:
                policy.refuse(REASON_MALFORMED, f"{policy.subject} is truncated or corrupt.")
            budget.charge_header()
            if not any(block):
                self._terminator()
                self._finish()
                return
            member = _header(policy, block)
            flag = member.type
            if flag in ARCHIVE_METADATA_TYPES:
                chain += 1
                label = ARCHIVE_METADATA_LABELS[flag]
                extent = _blocks(policy, member.size, label)
                budget.charge_metadata(extent, label, chain)
                record = _read_record(policy, stream, extent, label)
                if flag in (ARCHIVE_GNU_LONGNAME_TYPE, ARCHIVE_GNU_LONGLINK_TYPE):
                    key = "path" if flag == ARCHIVE_GNU_LONGNAME_TYPE else "linkpath"
                    long_fields[key] = _long_value(record)
                else:
                    fields = _pax_fields(policy, record, label)
                    if flag == ARCHIVE_PAX_GLOBAL_TYPE:
                        global_fields.update(fields)
                    else:
                        extended_fields.update(fields)
                continue
            budget.charge_member()
            _apply_metadata(policy, member, {**long_fields, **global_fields, **extended_fields})
            kind = kind_of(typeflag(member))
            extent = _blocks(policy, member.size, f"member {member.name!r}") if member.size else 0
            event = MemberEvent(
                walk=self, header=member, path=member.name, kind=kind,
                mode=member.mode & 0o7777, size=member.size,
                link_target=member.linkname if kind in (KIND_SYMLINK, KIND_HARDLINK) else None,
                extent=extent)
            budget.charge_payload(member.size)
            if policy.validate is not None:
                policy.validate(event)
            self._kinds[_KIND_BUCKET.get(kind, "other")] += 1
            self._current = event
            yield event
            self._current = None
            if event._extent > event._served:
                _drain(policy, stream, event._extent - event._served)
            extended_fields = {}
            long_fields = {}
            chain = 0


# --- entry points ------------------------------------------------------------------------------

def open_archive_stream(stream: Any, policy: ArchivePolicy) -> ArchiveWalk:
    """Walk a tar container over any readable, seekable stream (no artifact identity).

    This is the entry for a caller that already holds a bounded, already-verified byte range and
    only needs the framing; nothing here can recheck an inode it was never given, so a summary
    from this entry reports `raw_bytes` and `sha256` as None.
    """
    container_stream, container = detect_container(policy, stream)
    return ArchiveWalk(policy, container_stream, container=container, inner=stream)


def open_archive(source: ArtifactSource, policy: ArchivePolicy, *,
                 reverify_content: bool = False) -> ArchiveWalk:
    """Walk a tar container held open on a pinned regular descriptor or one window inside it.

    The descriptor must already be `pin()`ned (hashed) or explicitly `attest()`ed (the caller
    verified this artifact's digest and size somewhere else, which is what FETCH's pull flow does
    before its guard runs): content is never exposed ahead of verification, and the identity is
    compared again when the walk finishes. `reverify_content` additionally re-hashes the region at
    completion, which is the only check that catches a same-size in-place write to the artifact
    while it is being walked; it costs a second pass, so a caller asks for it deliberately.
    """
    if not source.pinned:
        policy.refuse(
            REASON_UNPINNED,
            f"{policy.subject} was not verified before its content was exposed.")
    source.measure()
    inner = source.container_stream()
    container_stream, container = detect_container(policy, inner)
    return ArchiveWalk(policy, container_stream, container=container, source=source, inner=inner,
                       reverify_content=reverify_content)


def walk_artifact(source: ArtifactSource, policy: ArchivePolicy, *,
                  reverify_content: bool = False) -> WalkSummary:
    """Walk a whole artifact and return its verified summary; used by validation-only callers."""
    walk = open_archive(source, policy, reverify_content=reverify_content)
    try:
        for _ in walk.members():
            pass
        return walk.complete()
    finally:
        walk.close()


# --- the build-side member policy ------------------------------------------------------------

# A declared symlink that is an ancestor of a member path is where tar would have written
# through that link. Resolution is lexical and this bound is the cycle guard: a link chain longer
# than this is a loop, not a path, and is refused rather than followed.
MAX_LINK_RESOLUTIONS = 16


class BuildContainment:
    """Build-side member policy: one declared archive root, literal relative links, no dereference.

    Every name is compared exactly, case-sensitively, lexically: this class never calls `stat`,
    `readlink`, `realpath` or `open`, so a symlink is metadata that a consumer stages as written
    rather than something the inspector resolves through the filesystem. A relative link whose
    lexical resolution stays inside the declared root is legitimate (the pinned CPython runtime's
    terminfo aliases are exactly that), and one whose resolution leaves it is refused; the same
    rule is applied to a member path that would be written *through* a declared link, resolved
    lexically against the links the archive itself declared.

    The FETCH guard deliberately does not use this: its prefix rule also refuses every `..`,
    user scope and symlink pivot, and that stricter policy stays as it is.
    """

    def __init__(self, root: str, policy: ArchivePolicy, *,
                 allowed_kinds: tuple[str, ...] = BUILD_KINDS,
                 max_member_bytes: int | None = None):
        if not isinstance(root, str) or not root or any(c in root for c in _UNSAFE_PATH_CHARS):
            raise ValueError("BuildContainment root must be a plain relative path.")
        if root.startswith("/") or _DRIVE_PATH.match(root) or ".." in root.split("/"):
            raise ValueError("BuildContainment root must stay inside the archive: relative, "
                             "absolute-free and without a parent lookup.")
        canonical = posixpath.normpath(root.rstrip("/"))
        if canonical != root.rstrip("/"):
            raise ValueError(f"BuildContainment root must be canonical, got {root!r}.")
        # "." is the honest way to declare an archive with no shared top-level directory: every
        # relative member is inside it, and a link still may not walk out with `..`.
        self.root = canonical
        self._policy = policy
        self._allowed = tuple(allowed_kinds)
        self._max_member_bytes = max_member_bytes
        self._seen: dict[str, str] = {}
        self._links: dict[str, str] = {}

    # --- helpers ---------------------------------------------------------------------------
    def _name(self, raw: Any, label: str) -> str:
        policy = self._policy
        if not isinstance(raw, str) or not raw or any(c in raw for c in _UNSAFE_PATH_CHARS):
            policy.refuse(REASON_MALFORMED,
                          f"{policy.subject} has an unusable {label}: {raw!r}.")
        if len(raw.encode("utf-8", "surrogatepass")) > policy.limits.max_name_bytes:
            policy.refuse(REASON_LIMIT, f"{policy.subject} has an over-long {label}.")
        return raw

    def _contained(self, candidate: str, label: str, raw: Any,
                   code: str = REASON_OUT_OF_ROOT) -> str:
        """Exact, case-sensitive, lexical containment inside the declared root. No casefolding.

        Nothing here touches the filesystem: a link target is resolved lexically against the
        directories the archive itself names, so `../` is legal while its resolution stays inside
        the declared root and is refused the moment it does not.
        """
        policy = self._policy
        if any(part == ".." for part in candidate.split("/")):
            policy.refuse(
                code,
                f"{policy.subject} {label} {raw!r} walks out of its directory, past the "
                f"declared root {self.root!r}.")
        if self.root != "." and candidate != self.root and not candidate.startswith(self.root + "/"):
            policy.refuse(
                code,
                f"{policy.subject} {label} {raw!r} is outside the declared root {self.root!r}.")
        return candidate

    def _through_links(self, path: str, raw: Any) -> str:
        """Resolve a path lexically through the symlinks this archive declared, bounded."""
        policy = self._policy
        current = path
        for _ in range(MAX_LINK_RESOLUTIONS):
            parts = [part for part in current.split("/") if part]
            ancestor = None
            for depth in range(len(parts) - 1, 0, -1):
                candidate = "/".join(parts[:depth])
                if candidate in self._links:
                    ancestor = candidate
                    break
            if ancestor is None:
                return current
            target = self._links[ancestor]
            base = posixpath.dirname(ancestor)
            joined = posixpath.normpath(posixpath.join(base, target)) + current[len(ancestor):]
            current = posixpath.normpath(joined)
        policy.refuse(
            REASON_SYMLINK_LOOP,
            f"{policy.subject} {raw!r} resolves through more than "
            f"{MAX_LINK_RESOLUTIONS} declared symlinks; that is a loop, not a path.")

    # --- the policy hook -------------------------------------------------------------------
    def validate(self, event: MemberEvent) -> None:
        policy = self._policy
        path = self._name(event.path, "member path")
        if path.startswith("/") or _DRIVE_PATH.match(path):
            policy.refuse(
                REASON_OUT_OF_ROOT,
                f"{policy.subject} member {path!r} is an absolute path outside the declared "
                f"root {self.root!r}.")
        if event.kind not in self._allowed:
            policy.refuse(
                REASON_UNSUPPORTED,
                f"{policy.subject} contains an unsupported entry type {event.kind!r}: {path!r}.")
        if event.size < 0:
            policy.refuse(
                REASON_MALFORMED,
                f"{policy.subject} declares a negative size for {path!r}.")
        if event.kind != KIND_REGULAR and event.size:
            policy.refuse(
                REASON_MALFORMED,
                f"{policy.subject} declares {event.size} payload bytes for the non-regular "
                f"entry {path!r}.")
        if (self._max_member_bytes is not None and event.kind == KIND_REGULAR
                and event.size > self._max_member_bytes):
            policy.refuse(
                REASON_LIMIT,
                f"{policy.subject} member {path!r} declares {event.size} bytes, over the "
                f"{self._max_member_bytes} byte per-member limit.")
        resolved = self._contained(posixpath.normpath(path), f"member {path!r}", path)
        resolved = self._contained(self._through_links(resolved, path),
                                   f"member {path!r}", path)
        if event.kind == KIND_SYMLINK:
            target = self._name(event.link_target, f"link target of {path!r}")
            if target.startswith("/") or _DRIVE_PATH.match(target):
                policy.refuse(
                    REASON_LINK_OUT_OF_ROOT,
                    f"{policy.subject} symlink {path!r} targets the absolute path {target!r}.")
            base = posixpath.dirname(resolved)
            link_resolved = posixpath.normpath(posixpath.join(base, target))
            if link_resolved == resolved:
                policy.refuse(
                    REASON_SYMLINK_LOOP,
                    f"{policy.subject} symlink {path!r} points at itself.")
            self._contained(self._through_links(link_resolved, target),
                            f"symlink target {target!r} of {path!r}", target,
                            REASON_LINK_OUT_OF_ROOT)
            self._links[resolved] = target
        previous = self._seen.get(resolved)
        if previous is not None and not (previous == event.kind == KIND_DIRECTORY):
            policy.refuse(
                REASON_DUPLICATE,
                f"{policy.subject} writes {resolved} twice ({previous!r} then {event.kind!r}).")
        self._seen[resolved] = event.kind
