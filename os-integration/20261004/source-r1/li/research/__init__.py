"""Local Intelligence shared research tools and frontier provider adapters (U12–U15)."""
from __future__ import annotations

from li.research.evidence import EvidenceRecord, cite_evidence_records, content_hash
from li.research.gemini_adapter import (
    GEMINI_CLI_FORBIDDEN,
    GEMINI_PREFERRED_ROUTE,
    GeminiAdapter,
)
from li.research.grok_adapter import GrokAdapter
from li.research.tools import (
    DEFAULT_PROBE_TIMEOUT_S,
    NetworkState,
    NetworkStatus,
    ResearchToolResult,
    ResearchTools,
    cite_evidence,
    extract_document,
    fetch_page,
    read_local_source,
    search_web,
)

__all__ = [
    "DEFAULT_PROBE_TIMEOUT_S",
    "EvidenceRecord",
    "GEMINI_CLI_FORBIDDEN",
    "GEMINI_PREFERRED_ROUTE",
    "GeminiAdapter",
    "GrokAdapter",
    "NetworkState",
    "NetworkStatus",
    "ResearchToolResult",
    "ResearchTools",
    "cite_evidence",
    "cite_evidence_records",
    "content_hash",
    "extract_document",
    "fetch_page",
    "read_local_source",
    "search_web",
]
