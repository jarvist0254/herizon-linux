"""OCR facet behind an injected engine -- adapter injection, failing CLOSED (HZ-062).

ARCHITECTURE §7 lists OCR as one of the eight facets of the semantic workspace, and §5.5
plus §5.4 decide what happens when it cannot run: an absent engine is a *structured*
``UNAVAILABLE`` with a code, never an empty list that reads as "nothing was found".  That
distinction is the entire module: a caller cannot tell "no text on the page" from "no
engine on the box" unless the code says so, and the second one is not an answer.

Injection follows ``li/voice`` (:mod:`li.voice.session` takes ``on_stop_playback`` /
``on_cancel_task`` callables and refuses when they are absent; ``probe_asr`` /
``probe_tts`` report ``NotReady`` rather than pretending): the engine is a callable the
composition root supplies, this lane never discovers, downloads or starts one, and the
facet is honest about which it did.

Why ``li/file_operations.py`` is *not* imported here: it already holds text extractors
(``_pdf_text``, ``_docx_text``), but its module scope also imports ``ctypes`` for
``KnownFolderDesktop`` -- a native-API assumption §13 #12 forbids in the shared query
contract.  A platform adapter may still pass one of those functions in as its engine; the
import then lives in the adapter, where it belongs.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

from li.hz.availability import AvailabilityState
from li.workspace.contract import (
    LIVE_GENERATION,
    Candidate,
    FacetOutcome,
    Ref,
    WorkspaceContractError,
)

CAPABILITY = "workspace.ocr"
FACET = "ocr"

#: Suffixes where text is not directly readable and an engine is genuinely needed.
OCR_CAPABLE: frozenset[str] = frozenset(
    {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".heic"}
)

CODE_ENGINE_ABSENT = "HZ_WORKSPACE_OCR_ENGINE_ABSENT"
CODE_ENGINE_FAILED = "HZ_WORKSPACE_OCR_ENGINE_FAILED"
CODE_FACET_DISABLED = "HZ_WORKSPACE_OCR_DISABLED"
CODE_LOW_CONFIDENCE = "HZ_WORKSPACE_OCR_LOW_CONFIDENCE"
CODE_NO_TEXT = "HZ_WORKSPACE_OCR_NO_TEXT"

#: Bounded operator copy; a whole page of prose in a search result is a UX bug and a
#: token-budget bug at once.
MAX_EXCERPT_CHARS = 240

#: ``(location, payload) -> str | OcrReading``.  An adapter may return bare text.
OcrEngine = Callable[[str, bytes], object]


@dataclass(frozen=True)
class OcrReading:
    """What an engine claims it saw, with the confidence it claims it."""

    text: str
    confidence: float = 1.0
    engine: str = "injected"

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise WorkspaceContractError("ocr text must be str")
        if isinstance(self.confidence, bool) or not isinstance(
            self.confidence, (int, float)
        ):
            raise WorkspaceContractError("confidence must be numeric")
        if not 0.0 <= float(self.confidence) <= 1.0:
            raise WorkspaceContractError("confidence must be in 0..1")
        if not self.engine.strip():
            raise WorkspaceContractError("engine identity is required")


def _as_reading(result: object) -> OcrReading:
    """Accept a bare ``str`` or an :class:`OcrReading`; refuse anything else.

    Refusing (rather than ``str(result)``) is deliberate: an engine that returns ``None``
    because it silently failed must not become the text ``"None"``.
    """
    if isinstance(result, OcrReading):
        return result
    if isinstance(result, str):
        return OcrReading(text=result)
    raise TypeError(f"ocr engine returned {type(result).__name__}, not str or OcrReading")


def ocr_capable(ref: Ref) -> bool:
    """Does this reference need OCR to be readable at all?"""
    name = ref.name.casefold()
    return any(name.endswith(suffix) for suffix in OCR_CAPABLE)


def _tokens(text: str) -> tuple[str, ...]:
    """Reuse the lane's identifier-aware tokenizer rather than forking a weaker one."""
    from li.rag.index import tokenize  # imported lazily: stdlib-only, but lazy keeps cost at zero

    return tuple(tokenize(text))


def _excerpt(text: str) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= MAX_EXCERPT_CHARS:
        return collapsed
    return collapsed[:MAX_EXCERPT_CHARS].rstrip() + "…"


class OcrFacet:
    """The OCR facet: probe, then read, and never report a lie about either.

    ``engine=None`` is the *normal* state of a fresh install (nothing is qualified yet),
    so the default report is ``UNAVAILABLE`` with :data:`CODE_ENGINE_ABSENT` -- which
    :class:`~li.workspace.contract.WorkspaceResult` counts as a non-complete read.
    """

    def __init__(
        self,
        engine: OcrEngine | None = None,
        *,
        enabled: bool = True,
        min_confidence: float = 0.0,
        capable: frozenset[str] = OCR_CAPABLE,
    ) -> None:
        if engine is not None and not callable(engine):
            raise WorkspaceContractError("ocr engine must be callable or None")
        if not 0.0 <= min_confidence <= 1.0:
            raise WorkspaceContractError("min_confidence must be in 0..1")
        self._engine = engine
        self._enabled = bool(enabled)
        self._min_confidence = float(min_confidence)
        self._capable = frozenset(capable)

    # --- probe ---------------------------------------------------------------

    @property
    def has_engine(self) -> bool:
        return self._engine is not None

    def probe(self) -> FacetOutcome:
        """§5.5 state of the facet, without touching a single artifact."""
        if not self._enabled:
            return FacetOutcome(
                facet=FACET,
                state=AvailabilityState.DISABLED,
                code=CODE_FACET_DISABLED,
                reason="the operator has disabled OCR for this workspace",
                next_action="capability.enable",
            )
        if self._engine is None:
            return FacetOutcome(
                facet=FACET,
                state=AvailabilityState.UNAVAILABLE,
                code=CODE_ENGINE_ABSENT,
                reason="no OCR engine is qualified on this host",
                next_action="adapter.provide_engine",
            )
        return FacetOutcome(facet=FACET, state=AvailabilityState.AVAILABLE)

    # --- read ----------------------------------------------------------------

    def read(
        self,
        records: Sequence[tuple[Ref, bytes]],
        *,
        observed_at: str,
        secret_values: Iterable[str] = (),
    ) -> FacetOutcome:
        """OCR each readable artifact and return the facet's honest state.

        ``records`` are ``(ref, payload)`` pairs the caller has *already* been permitted
        to open (``AclScope.may_read`` gates them upstream); this facet never re-opens a
        location, so it cannot become a route around the scope.
        """
        probe = self.probe()
        if probe.state is not AvailabilityState.AVAILABLE:
            return probe

        candidates: list[Candidate] = []
        unread_refs: list[str] = []
        skipped_refs: list[str] = []
        last_error = ""
        secrets = tuple(secret_values)
        for ref, payload in records:
            if not isinstance(ref, Ref):
                raise WorkspaceContractError("ocr records must carry a Ref")
            if not ocr_capable(ref):
                # Not an image or a scanned document: nothing for OCR to say.  Named as a
                # skip, which keeps the facet *inconclusive* rather than quietly empty.
                skipped_refs.append(ref.wire)
                continue
            if payload is None:
                unread_refs.append(ref.wire)
                continue
            try:
                reading = _as_reading(self._engine(ref.location, bytes(payload)))
            except Exception as exc:  # noqa: BLE001 - an engine failure is a refusal
                unread_refs.append(ref.wire)
                last_error = type(exc).__name__
                continue
            text = reading.text
            if reading.confidence < self._min_confidence:
                # A guess below the floor is not offered as a match; it is named, so a
                # caller can tell "no text" from "text we did not trust".
                unread_refs.append(ref.wire)
                last_error = CODE_LOW_CONFIDENCE
                continue
            if not text.strip():
                candidates.append(
                    _no_text_candidate(ref, observed_at=observed_at, secrets=secrets)
                )
                continue
            candidates.append(
                Candidate(
                    ref=ref,
                    facet=FACET,
                    obj_type=_obj_type(ref),
                    label=ref.name,
                    terms=_tokens(text),
                    excerpt=_excerpt(text),
                    digest=_payload_digest(payload),
                    observed_at=observed_at,
                    index_generation=LIVE_GENERATION,
                    provenance_source="derived",
                    trust="trusted",
                    secret_values=secrets,
                )
            )

        unread_refs = sorted(set(unread_refs))
        skipped_refs = sorted(set(skipped_refs))
        if candidates and unread_refs:
            state = AvailabilityState.DEGRADED
            code = CODE_ENGINE_FAILED
            reason = f"{len(unread_refs)} artifact(s) could not be read by the OCR engine"
        elif unread_refs and not candidates:
            # Everything that needed OCR failed: the facet did not run.  An empty
            # candidate list here would be the exact lie §5.4 forbids.
            state = AvailabilityState.UNAVAILABLE
            code = CODE_ENGINE_FAILED
            reason = (
                f"the OCR engine could not read any of the {len(unread_refs)} artifact(s)"
            )
        else:
            state = AvailabilityState.AVAILABLE
            code = ""
            reason = ""
        return FacetOutcome(
            facet=FACET,
            state=state,
            candidates=tuple(candidates),
            code=code,
            reason=reason,
            unread_refs=tuple(unread_refs),
            skipped_refs=tuple(skipped_refs),
            next_action="adapter.review_engine" if code else "operator.review",
        )


def _obj_type(ref: Ref) -> str:
    return "file"


def _payload_digest(payload: bytes) -> str:
    from li.workspace.freshness import digest_of_bytes

    return digest_of_bytes(bytes(payload))


def _no_text_candidate(
    ref: Ref, *, observed_at: str, secrets: tuple[str, ...]
) -> Candidate:
    """A confirmed-blank artifact: the facet *did* run and found no text.

    It carries a marker term so a caller can distinguish "engine read this page and it is
    empty" from "this page never reached the engine" (the latter is absent from the result
    entirely and shows up as ``unreadable``).
    """
    return Candidate(
        ref=ref,
        facet=FACET,
        obj_type="file",
        label=ref.name,
        terms=(CODE_NO_TEXT.casefold(),),
        excerpt="",
        digest=_payload_digest(b""),
        observed_at=observed_at,
        index_generation=LIVE_GENERATION,
        provenance_source="derived",
        trust="trusted",
        secret_values=secrets,
    )
