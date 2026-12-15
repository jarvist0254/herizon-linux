"""Evidence records and citation helpers for shared research tools (JARVIS §9)."""
from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence


_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def content_hash(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8", errors="replace")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def strip_html(html: str, *, max_chars: int = 8_000) -> str:
    text = _TAG_RE.sub(" ", html)
    text = _WS_RE.sub(" ", text).strip()
    if len(text) > max_chars:
        return text[: max_chars - 1] + "…"
    return text


def html_title(html: str, fallback: str = "") -> str:
    match = _TITLE_RE.search(html)
    if not match:
        return fallback
    title = _WS_RE.sub(" ", _TAG_RE.sub("", match.group(1))).strip()
    return title or fallback


@dataclass(frozen=True)
class EvidenceRecord:
    """Provenance-bearing research evidence (URL or local path)."""

    url: str | None
    path: str | None
    title: str
    retrieved_time: str
    content_hash: str
    extract: str
    method: str
    access_status: str
    published_time: str | None = None

    def __post_init__(self) -> None:
        if self.url is None and self.path is None:
            raise ValueError("EvidenceRecord requires url or path")
        for name in (
            "title",
            "retrieved_time",
            "content_hash",
            "extract",
            "method",
            "access_status",
        ):
            if not isinstance(getattr(self, name), str):
                raise ValueError(f"{name} must be a string")

    @property
    def source_ref(self) -> str:
        if self.url:
            return self.url
        assert self.path is not None
        return self.path

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def cite_evidence_records(
    records: Sequence[EvidenceRecord] | Iterable[EvidenceRecord],
    *,
    include_unavailable: bool = False,
) -> tuple[dict[str, Any], ...]:
    """Stable citation objects for UI/voice — not shell-executable content."""
    allowed = {"ok", "snippet_only"}
    cites: list[dict[str, Any]] = []
    index = 0
    for record in records:
        if record.access_status not in allowed and not include_unavailable:
            continue
        index += 1
        cites.append(
            {
                "index": index,
                "title": record.title,
                "url": record.url,
                "path": record.path,
                "retrieved_time": record.retrieved_time,
                "published_time": record.published_time,
                "content_hash": record.content_hash,
                "method": record.method,
                "access_status": record.access_status,
                "extract": record.extract[:500] if record.extract else "",
            }
        )
    return tuple(cites)


def evidence_from_mapping(data: Mapping[str, Any]) -> EvidenceRecord:
    return EvidenceRecord(
        url=data.get("url"),
        path=data.get("path"),
        title=str(data.get("title") or ""),
        retrieved_time=str(data.get("retrieved_time") or utc_now_iso()),
        content_hash=str(data.get("content_hash") or content_hash("")),
        extract=str(data.get("extract") or data.get("snippet") or ""),
        method=str(data.get("method") or "unknown"),
        access_status=str(data.get("access_status") or "NOT_CHECKED"),
        published_time=data.get("published_time"),
    )
