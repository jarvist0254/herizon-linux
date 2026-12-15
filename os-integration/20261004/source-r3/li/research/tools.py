"""Shared research tool operations and network state (JARVIS §9 / U14 / U16).

Network probes are explicit, timeout-bounded, and never run at construction so
local startup cannot block on WAN reachability.
"""
from __future__ import annotations

import socket
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from li.research.evidence import (
    EvidenceRecord,
    cite_evidence_records,
    content_hash,
    html_title,
    strip_html,
    utc_now_iso,
)

DEFAULT_PROBE_TIMEOUT_S = 0.75
DEFAULT_HTTP_TIMEOUT_S = 5.0
_MAX_BODY_BYTES = 1_000_000
_PROBE_HOSTS = (
    ("1.1.1.1", 443),
    ("8.8.8.8", 53),
)


class NetworkState(str, Enum):
    UNKNOWN = "unknown"
    OFFLINE = "offline"
    ONLINE = "online"
    DEGRADED = "degraded"


@dataclass(frozen=True)
class NetworkStatus:
    state: NetworkState
    probed: bool
    reason: str
    checked_at: float | None = None
    latency_ms: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "probed": self.probed,
            "reason": self.reason,
            "checked_at": self.checked_at,
            "latency_ms": self.latency_ms,
        }


@dataclass(frozen=True)
class ResearchToolResult:
    operation: str
    ok: bool
    access_status: str
    records: tuple[EvidenceRecord, ...]
    network_state: NetworkState
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "operation": self.operation,
            "ok": self.ok,
            "access_status": self.access_status,
            "records": [r.as_dict() for r in self.records],
            "network_state": self.network_state.value,
            "reason": self.reason,
        }


ProbeFn = Callable[[float], Any]
HttpGetFn = Callable[[str, float], tuple[int, dict[str, str], bytes]]
SearchProviderFn = Callable[[str, float], list[dict[str, Any]]]


def _default_probe(timeout_s: float) -> bool:
    """TCP reachability to well-known resolvers — not a full internet guarantee."""
    deadline = time.perf_counter() + max(0.05, timeout_s)
    last_error: Exception | None = None
    for host, port in _PROBE_HOSTS:
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            break
        try:
            with socket.create_connection((host, port), timeout=remaining):
                return True
        except OSError as exc:
            last_error = exc
            continue
    if last_error is not None:
        raise last_error
    return False


def _default_http_get(url: str, timeout_s: float) -> tuple[int, dict[str, str], bytes]:
    req = Request(url, headers={"User-Agent": "LocalIntelligence-Research/1.0"})
    with urlopen(req, timeout=timeout_s) as resp:  # noqa: S310 — intentional research fetch
        raw = resp.read(_MAX_BODY_BYTES + 1)
        headers = {k.lower(): v for k, v in resp.headers.items()}
        status = getattr(resp, "status", None) or resp.getcode() or 200
        return int(status), headers, raw[:_MAX_BODY_BYTES]


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return path.resolve() == root.resolve()


class ResearchTools:
    """Typed semantic research operations available to every reasoning role."""

    def __init__(
        self,
        *,
        probe: ProbeFn | None = None,
        probe_timeout_s: float = DEFAULT_PROBE_TIMEOUT_S,
        cache_ttl_s: float = 30.0,
        http_get: HttpGetFn | None = None,
        search_provider: SearchProviderFn | None = None,
        approved_roots: Sequence[str | Path] = (),
        http_timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
    ) -> None:
        self._probe = probe if probe is not None else _default_probe
        self._probe_timeout_s = float(probe_timeout_s)
        self._cache_ttl_s = float(cache_ttl_s)
        self._http_get = http_get if http_get is not None else _default_http_get
        self._search_provider = search_provider
        self._approved_roots = tuple(Path(p) for p in approved_roots)
        self._http_timeout_s = float(http_timeout_s)
        # Never probe at construction — startup stays local-only.
        self._status = NetworkStatus(
            state=NetworkState.UNKNOWN,
            probed=False,
            reason="not_probed",
        )

    @property
    def network_status(self) -> NetworkStatus:
        return self._status

    def refresh_network_state(self, *, force: bool = False) -> NetworkStatus:
        now = time.perf_counter()
        if (
            not force
            and self._status.probed
            and self._status.checked_at is not None
            and (now - self._status.checked_at) < self._cache_ttl_s
        ):
            return self._status

        started = time.perf_counter()
        # Do not use context-manager shutdown(wait=True): a hung probe must not
        # block local interactivity after the timeout fires.
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            future = pool.submit(self._probe, self._probe_timeout_s)
            try:
                outcome = future.result(timeout=self._probe_timeout_s + 0.25)
            except FuturesTimeout:
                future.cancel()
                self._status = NetworkStatus(
                    state=NetworkState.OFFLINE,
                    probed=True,
                    reason="probe_timeout",
                    checked_at=time.perf_counter(),
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                )
                return self._status
        except OSError as exc:
            reason = "probe_error"
            msg = str(exc).lower()
            if "name" in msg or "resolve" in msg or "dns" in msg:
                reason = "dns_failure"
            elif "connect" in msg or "refused" in msg or "network" in msg:
                reason = "connection_failure"
            self._status = NetworkStatus(
                state=NetworkState.OFFLINE,
                probed=True,
                reason=reason,
                checked_at=time.perf_counter(),
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
            return self._status
        except Exception:
            self._status = NetworkStatus(
                state=NetworkState.OFFLINE,
                probed=True,
                reason="probe_error",
                checked_at=time.perf_counter(),
                latency_ms=(time.perf_counter() - started) * 1000.0,
            )
            return self._status
        finally:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                # Python without cancel_futures
                pool.shutdown(wait=False)

        latency = (time.perf_counter() - started) * 1000.0
        if outcome is True or outcome == "online":
            state, reason = NetworkState.ONLINE, "reachable"
        elif outcome is False or outcome == "offline":
            state, reason = NetworkState.OFFLINE, "unreachable"
        elif isinstance(outcome, str) and outcome.lower() == "degraded":
            state, reason = NetworkState.DEGRADED, "degraded"
        elif isinstance(outcome, str):
            # Unknown string from custom probe — treat as degraded signal.
            state, reason = NetworkState.DEGRADED, outcome.lower()
        else:
            state, reason = NetworkState.DEGRADED, "partial"

        self._status = NetworkStatus(
            state=state,
            probed=True,
            reason=reason,
            checked_at=time.perf_counter(),
            latency_ms=latency,
        )
        return self._status

    def _ensure_state_for_network_op(self) -> NetworkStatus:
        if not self._status.probed:
            return self.refresh_network_state()
        return self._status

    def _network_blocked(self) -> bool:
        status = self._ensure_state_for_network_op()
        return status.state in {NetworkState.OFFLINE, NetworkState.UNKNOWN}

    def search_web(self, query: str) -> ResearchToolResult:
        query = (query or "").strip()
        if not query:
            return ResearchToolResult(
                operation="search_web",
                ok=False,
                access_status="NOT_CHECKED",
                records=(),
                network_state=self._status.state,
                reason="empty_query",
            )
        status = self._ensure_state_for_network_op()
        if status.state is NetworkState.OFFLINE:
            return ResearchToolResult(
                operation="search_web",
                ok=False,
                access_status="offline",
                records=(),
                network_state=status.state,
                reason="network_offline",
            )
        if status.state is NetworkState.UNKNOWN:
            return ResearchToolResult(
                operation="search_web",
                ok=False,
                access_status="unavailable",
                records=(),
                network_state=status.state,
                reason="network_not_probed",
            )
        if self._search_provider is None:
            return ResearchToolResult(
                operation="search_web",
                ok=False,
                access_status="unavailable",
                records=(),
                network_state=status.state,
                reason="no_search_provider",
            )
        try:
            raw_hits = self._search_provider(query, self._http_timeout_s) or []
        except Exception as exc:  # noqa: BLE001 — surface as unavailable evidence
            access = "unavailable"
            if status.state is NetworkState.DEGRADED:
                access = "unavailable"
            return ResearchToolResult(
                operation="search_web",
                ok=False,
                access_status=access,
                records=(),
                network_state=status.state,
                reason=f"search_error:{type(exc).__name__}",
            )
        records: list[EvidenceRecord] = []
        for hit in raw_hits:
            if not isinstance(hit, dict):
                continue
            url = hit.get("url")
            if not isinstance(url, str) or not url:
                continue
            snippet = str(hit.get("snippet") or hit.get("extract") or "")
            title = str(hit.get("title") or url)
            records.append(
                EvidenceRecord(
                    url=url,
                    path=None,
                    title=title,
                    retrieved_time=utc_now_iso(),
                    content_hash=content_hash(snippet or url),
                    extract=snippet,
                    method="search_web",
                    # Snippets alone are not full-page proof.
                    access_status="snippet_only" if snippet else "ok",
                    published_time=hit.get("published_time")
                    if isinstance(hit.get("published_time"), str)
                    else None,
                )
            )
        ok = bool(records)
        # Operation succeeded if hits returned; individual rows may be snippet_only.
        return ResearchToolResult(
            operation="search_web",
            ok=ok,
            access_status="ok" if ok else "unavailable",
            records=tuple(records),
            network_state=status.state,
            reason="ok" if ok else "no_hits",
        )

    def fetch_page(self, url: str) -> ResearchToolResult:
        url = (url or "").strip()
        status = self._ensure_state_for_network_op()
        if not url:
            return ResearchToolResult(
                operation="fetch_page",
                ok=False,
                access_status="NOT_CHECKED",
                records=(),
                network_state=status.state,
                reason="empty_url",
            )
        if status.state is NetworkState.OFFLINE:
            rec = EvidenceRecord(
                url=url,
                path=None,
                title="",
                retrieved_time=utc_now_iso(),
                content_hash=content_hash(""),
                extract="",
                method="fetch_page",
                access_status="offline",
            )
            return ResearchToolResult(
                operation="fetch_page",
                ok=False,
                access_status="offline",
                records=(rec,),
                network_state=status.state,
                reason="network_offline",
            )
        if status.state is NetworkState.UNKNOWN:
            rec = EvidenceRecord(
                url=url,
                path=None,
                title="",
                retrieved_time=utc_now_iso(),
                content_hash=content_hash(""),
                extract="",
                method="fetch_page",
                access_status="unavailable",
            )
            return ResearchToolResult(
                operation="fetch_page",
                ok=False,
                access_status="unavailable",
                records=(rec,),
                network_state=status.state,
                reason="network_not_probed",
            )
        try:
            code, headers, body = self._http_get(url, self._http_timeout_s)
        except HTTPError as exc:
            access = "unavailable"
            if exc.code in {401, 403}:
                access = "auth_required"
            elif exc.code in {402, 429}:
                access = "unavailable"
            rec = EvidenceRecord(
                url=url,
                path=None,
                title="",
                retrieved_time=utc_now_iso(),
                content_hash=content_hash(""),
                extract="",
                method="fetch_page",
                access_status=access,
            )
            return ResearchToolResult(
                operation="fetch_page",
                ok=False,
                access_status=access,
                records=(rec,),
                network_state=status.state,
                reason=f"http_{exc.code}",
            )
        except (URLError, TimeoutError, OSError) as exc:
            rec = EvidenceRecord(
                url=url,
                path=None,
                title="",
                retrieved_time=utc_now_iso(),
                content_hash=content_hash(""),
                extract="",
                method="fetch_page",
                access_status="unavailable",
            )
            return ResearchToolResult(
                operation="fetch_page",
                ok=False,
                access_status="unavailable",
                records=(rec,),
                network_state=status.state,
                reason=f"fetch_error:{type(exc).__name__}",
            )
        except Exception as exc:  # noqa: BLE001
            rec = EvidenceRecord(
                url=url,
                path=None,
                title="",
                retrieved_time=utc_now_iso(),
                content_hash=content_hash(""),
                extract="",
                method="fetch_page",
                access_status="unavailable",
            )
            return ResearchToolResult(
                operation="fetch_page",
                ok=False,
                access_status="unavailable",
                records=(rec,),
                network_state=status.state,
                reason=f"fetch_error:{type(exc).__name__}",
            )

        ctype = (headers.get("content-type") or "").lower()
        text: str
        title: str
        if "html" in ctype or body.lstrip().startswith((b"<", b"<!")):
            try:
                text_html = body.decode("utf-8", errors="replace")
            except Exception:
                text_html = body.decode("latin-1", errors="replace")
            title = html_title(text_html, fallback=url)
            text = strip_html(text_html)
        else:
            text = body.decode("utf-8", errors="replace")
            title = url.rsplit("/", 1)[-1] or url

        if code >= 400:
            access = "auth_required" if code in {401, 403} else "unavailable"
            rec = EvidenceRecord(
                url=url,
                path=None,
                title=title,
                retrieved_time=utc_now_iso(),
                content_hash=content_hash(body),
                extract=text[:2000],
                method="fetch_page",
                access_status=access,
            )
            return ResearchToolResult(
                operation="fetch_page",
                ok=False,
                access_status=access,
                records=(rec,),
                network_state=status.state,
                reason=f"http_{code}",
            )

        rec = EvidenceRecord(
            url=url,
            path=None,
            title=title,
            retrieved_time=utc_now_iso(),
            content_hash=content_hash(body),
            extract=text,
            method="fetch_page",
            access_status="ok",
        )
        return ResearchToolResult(
            operation="fetch_page",
            ok=True,
            access_status="ok",
            records=(rec,),
            network_state=status.state,
            reason="ok",
        )

    def extract_document(self, source: str | Path) -> ResearchToolResult:
        path = Path(source)
        rec = self.read_local_source(path)
        if rec.access_status != "ok":
            return ResearchToolResult(
                operation="extract_document",
                ok=False,
                access_status=rec.access_status,
                records=(rec,),
                network_state=self._status.state,
                reason=rec.access_status,
            )
        # Re-tag method; refine HTML title/extract when applicable.
        raw_path = Path(rec.path) if rec.path else path
        try:
            data = raw_path.read_bytes()[:_MAX_BODY_BYTES]
        except OSError:
            return ResearchToolResult(
                operation="extract_document",
                ok=False,
                access_status="unavailable",
                records=(rec,),
                network_state=self._status.state,
                reason="read_error",
            )
        text: str
        title = rec.title
        if raw_path.suffix.lower() in {".html", ".htm"} or data.lstrip().startswith((b"<", b"<!")):
            html = data.decode("utf-8", errors="replace")
            title = html_title(html, fallback=raw_path.name)
            text = strip_html(html)
        else:
            text = data.decode("utf-8", errors="replace")
        out = EvidenceRecord(
            url=None,
            path=str(raw_path.resolve()),
            title=title,
            retrieved_time=utc_now_iso(),
            content_hash=content_hash(data),
            extract=text,
            method="extract_document",
            access_status="ok",
        )
        return ResearchToolResult(
            operation="extract_document",
            ok=True,
            access_status="ok",
            records=(out,),
            network_state=self._status.state,
            reason="ok",
        )

    def read_local_source(self, path: str | Path) -> EvidenceRecord:
        raw = Path(path)
        try:
            resolved = raw.resolve()
        except OSError:
            return EvidenceRecord(
                url=None,
                path=str(path),
                title=Path(path).name,
                retrieved_time=utc_now_iso(),
                content_hash=content_hash(""),
                extract="",
                method="read_local_source",
                access_status="unavailable",
            )

        if self._approved_roots:
            if not any(_inside(resolved, root) for root in self._approved_roots):
                return EvidenceRecord(
                    url=None,
                    path=str(resolved),
                    title=resolved.name,
                    retrieved_time=utc_now_iso(),
                    content_hash=content_hash(""),
                    extract="",
                    method="read_local_source",
                    access_status="denied",
                )

        if not resolved.is_file():
            return EvidenceRecord(
                url=None,
                path=str(resolved),
                title=resolved.name,
                retrieved_time=utc_now_iso(),
                content_hash=content_hash(""),
                extract="",
                method="read_local_source",
                access_status="missing" if not resolved.exists() else "unavailable",
            )

        try:
            data = resolved.read_bytes()[:_MAX_BODY_BYTES]
        except OSError:
            return EvidenceRecord(
                url=None,
                path=str(resolved),
                title=resolved.name,
                retrieved_time=utc_now_iso(),
                content_hash=content_hash(""),
                extract="",
                method="read_local_source",
                access_status="unavailable",
            )

        if resolved.suffix.lower() in {".html", ".htm"}:
            html = data.decode("utf-8", errors="replace")
            title = html_title(html, fallback=resolved.name)
            extract = strip_html(html)
        else:
            title = resolved.name
            extract = data.decode("utf-8", errors="replace")

        return EvidenceRecord(
            url=None,
            path=str(resolved),
            title=title,
            retrieved_time=utc_now_iso(),
            content_hash=content_hash(data),
            extract=extract,
            method="read_local_source",
            access_status="ok",
        )

    def cite_evidence(
        self,
        records: Sequence[EvidenceRecord] | Iterable[EvidenceRecord],
        *,
        include_unavailable: bool = False,
    ) -> tuple[dict[str, Any], ...]:
        return cite_evidence_records(records, include_unavailable=include_unavailable)


# Module-level aliases matching the semantic operation names in JARVIS §9.2
def search_web(query: str, **kwargs: Any) -> ResearchToolResult:
    return ResearchTools(**kwargs).search_web(query)


def fetch_page(url: str, **kwargs: Any) -> ResearchToolResult:
    return ResearchTools(**kwargs).fetch_page(url)


def extract_document(source: str | Path, **kwargs: Any) -> ResearchToolResult:
    return ResearchTools(**kwargs).extract_document(source)


def read_local_source(path: str | Path, **kwargs: Any) -> EvidenceRecord:
    return ResearchTools(**kwargs).read_local_source(path)


def cite_evidence(
    records: Sequence[EvidenceRecord] | Iterable[EvidenceRecord],
    **kwargs: Any,
) -> tuple[dict[str, Any], ...]:
    include_unavailable = bool(kwargs.pop("include_unavailable", False))
    return ResearchTools(**kwargs).cite_evidence(
        records, include_unavailable=include_unavailable
    )
