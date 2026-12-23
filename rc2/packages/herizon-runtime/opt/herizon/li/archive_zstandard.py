"""Bounded Zstandard container decoder for the shared streaming core (BUILD-only opt-in).

This module is a *framing reader* that sits directly beneath the one accepted TAR scanner in
`archive_stream`. It owns exactly two things and nothing else: the decoder's own memory, and the
compressed stream's end. The scanner keeps owning every member, header, metadata and expansion
budget; this backend never parses tar, never interprets a header, and never buffers a whole
container or a whole frame.

It drives the qualified official Debian `python3-zstandard` 0.23.0 **CFFI** backend's own
`ffi`/`lib` objects (`zstandard.backend_cffi`) at the C symbol `ZSTD_decompressStream`, rather
than the higher-level Python wrappers, because the two wrappers the task singled out are both
unsafe for a bounded reader:

* `decompressobj().decompress` hands back every chunk it produced in one call, so a single
  request can expand an arbitrary amount of data into this reader at once; and
* `stream_reader`/`ZstdDecompressionReader` can report a clean end when the underlying frame
  actually stopped short of its own end, hiding an incomplete frame behind an empty read.

Instead the adapter feeds one bounded input window at a time and pulls at most one bounded output
buffer per call, so `read()` never grows past one chunk no matter how compressible the input is.

The `ZSTD_DCtx_setMaxWindowSize` ceiling is passed a **byte** value directly, matching what the
packaged `_ensure_dctx` does (`lib.ZSTD_DCtx_setMaxWindowSize(self._dctx, self._max_window_size)`
forwards its argument without scaling). The python-zstandard docstring calls `max_window_size`
"kibibytes", but the underlying C entry point it forwards to takes bytes and was measured here to
be in bytes: a frame declaring a 2 MiB (2097152-byte) window decodes with a bound of `2097152` and
is refused with a bound of `1048576`, and the value `2098` one would pass if the unit were KiB is
likewise refused. The decoder maximum is therefore stated in bytes and capped at
`MAX_DECODE_WINDOW_BYTES`.

Frame semantics the decoder guarantees (each was exercised adversarially, not assumed):

* the framed container's own checksum is verified to full EOF: a corrupt checksum, a truncated
  frame tail, or a truncated frame header is refused, never reported as a clean end;
* concatenated frames are decoded through to the container's real end - including when the tar
  terminator is reached inside an earlier frame, the trailing frames still have to decode;
* trailing garbage after a completed frame, or a frame that ends mid-stream at the descriptor's
  end, is refused rather than silently accepted;
* a frame that needs a dictionary (never supplied here) or a window larger than the bound is
  refused, not decoded;
* a missing or incompatible binding fails closed with an honest refusal.
"""

from __future__ import annotations

from .archive_stream import (
    ARCHIVE_STREAM_ERRORS,
    REASON_LIMIT,
    REASON_MALFORMED,
    REASON_UNSUPPORTED,
)

# Decoder-owned ceilings. The scanner owns member/header/expansion budgets; this backend owns only
# decoder memory and the compressed end. Every request, input window and output buffer here is at
# most _IO_CHUNK bytes, and `read(-1)` means "at most one more chunk", never "everything".
MAX_DECODE_WINDOW_BYTES = 128 * 1024 * 1024
_IO_CHUNK = 64 * 1024

# The exact CFFI entry points this adapter drives. `zstandard` may select its C-extension backend
# as its primary interface, but `zstandard.backend_cffi` always exposes the same `ffi`/`lib`, and
# that is the qualified signed surface this decoder is allowed to use. The import is guarded so an
# absent binding is an honest refusal here rather than an import-time crash in the core.
try:
    from zstandard.backend_cffi import ffi as _ffi, lib as _lib
    _BINDING_IMPORT_ERROR: BaseException | None = None
except BaseException as exc:  # pragma: no cover - exercised only when the binding is absent
    _ffi = None
    _lib = None
    _BINDING_IMPORT_ERROR = exc

# The symbols the adapter actually calls. Anything missing is an incompatible interface and fails
# closed, rather than being worked around with ctypes or a second parser.
_REQUIRED_LIB = (
    "ZSTD_createDCtx",
    "ZSTD_freeDCtx",
    "ZSTD_sizeof_DCtx",
    "ZSTD_DCtx_reset",
    "ZSTD_reset_session_only",
    "ZSTD_DCtx_setMaxWindowSize",
    "ZSTD_DCtx_setParameter",
    "ZSTD_d_format",
    "ZSTD_f_zstd1",
    "ZSTD_decompressStream",
    "ZSTD_isError",
    "ZSTD_getErrorName",
)


def binding_available():
    """Report whether the qualified binding and its required interface are actually usable.

    `archive_stream.detect_container` and the BUILD tests use this to give an honest skip/refusal
    instead of pretending a walk happened when the signed binding is not on the path.
    """
    if _lib is None or _ffi is None:
        return False, f"import error: {_BINDING_IMPORT_ERROR!r}"
    missing = [name for name in _REQUIRED_LIB if not hasattr(_lib, name)]
    if missing:
        return False, "binding lacks " + ", ".join(missing)
    return True, "ok"


class ZstdBoundedStream:
    """A readable, non-seekable, one-chunk-at-a-time reader over a zstd container's bytes.

    It implements the same framing interface the shared scanner already uses for
    `XzBoundedStream` (`readable`/`seekable`/`read`/`close`), so the scanner cannot tell the
    difference and stays the only reader of decompressed bytes. `read()` returns at most one
    bounded chunk and only returns empty once the container has reached its own verified end;
    a stream that stops inside a frame raises a refusal instead of masquerading as EOF.
    """

    def __init__(self, handle, name, *, policy, max_window_bytes):
        self._policy = policy
        self._subject = policy.subject
        self._handle = handle
        self._max_window_bytes = max_window_bytes

        # --- fail closed: binding present, API compatible, bound finite ---------------------
        available, detail = binding_available()
        if not available:
            policy.refuse(
                REASON_UNSUPPORTED,
                f"{self._subject} opts into zstd inspection but its decoder binding is not "
                f"usable ({detail}).")
        if isinstance(max_window_bytes, bool) or not isinstance(max_window_bytes, int):
            policy.refuse(
                REASON_UNSUPPORTED,
                f"{self._subject} zstd window bound must be an int, not "
                f"{type(max_window_bytes).__name__}.")
        if not 0 < max_window_bytes <= MAX_DECODE_WINDOW_BYTES:
            policy.refuse(
                REASON_UNSUPPORTED,
                f"{self._subject} zstd window bound {max_window_bytes} is not finite and within "
                f"{MAX_DECODE_WINDOW_BYTES} bytes.")

        # --- decoder staging state (all bounded to one chunk) ------------------------------
        self._out = bytearray()
        self._in = b""
        self._in_pos = 0
        self._done = False
        self._closed = False
        self._at_source_eof = False
        self._fed = False        # at least one non-empty input window has been handed to libzstd
        self._boundary = True    # the last decoder call left us on a frame boundary

        self._out_buffer = _ffi.new("ZSTD_outBuffer *")
        self._in_buffer = _ffi.new("ZSTD_inBuffer *")
        self._out_mem = _ffi.new("char[]", _IO_CHUNK)

        dctx = _lib.ZSTD_createDCtx()
        if dctx == _ffi.NULL:
            policy.refuse(
                REASON_LIMIT,
                f"{self._subject} zstd decoder context could not be allocated.")
        # `ffi.gc` releases the context exactly as the packaged decompressor does; dropping the
        # reference (on close) frees it without a manual double-free.
        self._dctx = _ffi.gc(dctx, _lib.ZSTD_freeDCtx, size=_lib.ZSTD_sizeof_DCtx(dctx))

        # Framed magic required: FORMAT_ZSTD1, never the magicless variant.
        if _lib.ZSTD_isError(
                _lib.ZSTD_DCtx_setParameter(dctx, _lib.ZSTD_d_format, _lib.ZSTD_f_zstd1)):
            policy.refuse(
                REASON_UNSUPPORTED,
                f"{self._subject} zstd binding rejected the framed (magic-required) format.")
        # A byte value, in bytes, exactly as the qualified `_ensure_dctx` forwards it.
        if _lib.ZSTD_isError(_lib.ZSTD_DCtx_setMaxWindowSize(dctx, max_window_bytes)):
            policy.refuse(
                REASON_UNSUPPORTED,
                f"{self._subject} zstd binding could not bound its window to {max_window_bytes} "
                "bytes.")

    # --- framing interface the scanner expects ---------------------------------------------
    def readable(self):
        return True

    def seekable(self):
        # Honest: the decompressed offsets are not the compressed descriptor's positions, so no
        # caller may treat this as a rewind map. The scanner drains forward instead.
        return False

    def close(self):
        self._closed = True
        self._done = True
        self._out = bytearray()
        self._in = b""
        self._in_pos = 0
        self._dctx = None

    def read(self, size=-1):
        """Return up to one bounded chunk of decompressed bytes; empty only at a verified end."""
        if self._closed:
            return b""
        want = _IO_CHUNK if size is None or size < 0 else min(int(size), _IO_CHUNK)
        # `_pump` either makes progress (consumes input / emits output), finalizes a clean end, or
        # raises - it never returns having accomplished nothing, so there is no spin to guard here.
        while len(self._out) < want and not self._done:
            self._pump(want - len(self._out))
        if not self._out:
            return b""
        take = bytes(self._out[:want])
        del self._out[:len(take)]
        return take

    # --- internals -------------------------------------------------------------------------
    def _in_exhausted(self):
        return self._in_pos >= len(self._in)

    def _refuse_malformed(self, message, exc=None):
        self._policy.refuse_from(
            REASON_MALFORMED, f"{self._subject} {message}.", exc)

    def _refuse_truncated(self):
        self._refuse_malformed("stops inside a zstd frame that never reached its own end")

    def _classify(self, zresult):
        """Turn one libzstd error code into the caller's refusal, honestly split by cause."""
        name = _ffi.string(_lib.ZSTD_getErrorName(zresult)).decode("utf-8", "replace")
        low = name.lower()
        if "memory" in low:
            self._policy.refuse(
                REASON_LIMIT,
                f"{self._subject} declares a zstd frame needing more than "
                f"{self._max_window_bytes} bytes of decoder memory ({name}).")
        if "dictionary" in low:
            self._policy.refuse(
                REASON_UNSUPPORTED,
                f"{self._subject} declares a zstd frame that needs a dictionary this reader "
                f"will not use ({name}).")
        self._refuse_malformed(f"holds a damaged zstd stream: {name}")

    def _load_window(self):
        """Take one bounded chunk of container bytes; a short read is source EOF, not a frame end."""
        try:
            data = self._handle.read(_IO_CHUNK)
        except self._policy.refusal:
            raise
        except ARCHIVE_STREAM_ERRORS as exc:
            self._policy.check(exc)
            self._refuse_malformed("cannot be read from its zstd container", exc)
        if not data:
            self._at_source_eof = True
            self._in = b""
            self._in_pos = 0
            return
        self._in = bytes(data)
        self._in_pos = 0

    def _finalize_at_eof(self):
        """At the descriptor's end, prove the container ended cleanly or refuse - never spin.

        Clean means at least one frame was fed *and* the last decoder result landed exactly on a
        frame boundary; a stream that ends there is the container's real EOF. Nothing fed means
        there was never a frame; a boundary that was never reached means the frame stopped short
        of its own end. Both are refusals, not a silent empty read that would let a truncated
        container pass as complete.
        """
        if self._fed and self._boundary:
            self._done = True
            return
        if not self._fed:
            self._refuse_malformed("holds no decodable zstd frame")
        self._refuse_truncated()

    def _pump(self, room):
        """Advance the decoder one step, pulling one bounded window at a time; never returns idle.

        Every call either consumes input or emits output (progress), or reaches a terminal state: a
        clean end (`_done`) or a refusal. A step that consumes an input window but produces no
        output bytes is still progress - a large frame's block header can be absorbed with nothing
        emitted yet - so the caller keeps pumping rather than mistaking that for truncation.
        """
        if self._done:
            return
        if self._in_exhausted():
            if self._at_source_eof:
                self._finalize_at_eof()
                return
            self._load_window()
            if self._in_exhausted():
                # `_load_window` only leaves the window empty by marking source EOF.
                self._finalize_at_eof()
                return
        out = self._out_buffer
        out.dst = self._out_mem
        out.size = min(room, _IO_CHUNK)
        out.pos = 0
        base = _ffi.from_buffer(self._in)
        ins = self._in_buffer
        ins.src = base + self._in_pos
        ins.size = len(self._in) - self._in_pos
        ins.pos = 0
        zresult = _lib.ZSTD_decompressStream(self._dctx, out, ins)
        if _lib.ZSTD_isError(zresult):
            self._classify(zresult)
        self._in_pos += ins.pos
        self._fed = True
        self._boundary = (zresult == 0)
        if out.pos:
            self._out += _ffi.buffer(self._out_mem, out.pos)[:]
        # A nonzero zresult means the frame still needs bytes; if this window is consumed the next
        # _pump tops off input, and a descriptor that ends before a boundary is a truncation
        # _finalize_at_eof turns into a refusal rather than a false EOF.
