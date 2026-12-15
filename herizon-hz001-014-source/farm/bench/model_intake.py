"""Deterministic commercial GGUF admission for the current-model tournament."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path


ALLOWED_LICENSES = frozenset({
    "apache-2.0", "mit", "bsd-2-clause", "bsd-3-clause", "mpl-2.0", "cc-by-4.0",
})
# These identifiers are explicitly labeled as research/non-commercial/community
# terms by their upstream license documents.  A generic Hub `other` or custom
# tag remains excluded: it is not evidence of a research grant.
RESEARCH_LICENSES = frozenset({
    "qwen-research", "research-only", "non-commercial",
    # Named community terms observed in the fresh, authenticated Hub receipt.
    # They are confined to the research tier so an overall result never implies
    # a commercial deployment grant.
    "gemma", "llama2", "llama3", "llama3.1", "llama3.2", "llama3.3", "llama4",
    "creativeml-openrail-m",
})
SEARCH_TERMS = ("code", "coder", "software-engineering", "agent")


def classify_license(license_id: str | None, tier: str) -> tuple[str, str | None]:
    """Return an explicit admission verdict for one declared policy tier."""
    if tier == "commercial":
        allowed = ALLOWED_LICENSES
    elif tier == "research":
        allowed = RESEARCH_LICENSES
    else:
        raise ValueError(f"unknown intake tier: {tier}")
    if license_id in allowed:
        return "admit", None
    reason = "license_not_commercial" if tier == "commercial" else "license_not_research_eligible"
    return "exclude", reason


def hub_retry_delay(error: Exception, *, attempt: int) -> int:
    """Respect Hub reset hints instead of retrying a known-limited request."""
    headers = getattr(error, "headers", None)
    retry_after = headers.get("Retry-After") if headers else None
    if retry_after and retry_after.isdigit():
        return max(1, int(retry_after))
    rate_limit = headers.get("RateLimit", "") if headers else ""
    reset = re.search(r"(?:^|;)t=(\d+)(?:;|$)", rate_limit)
    if getattr(error, "code", None) == 429 and reset:
        return max(1, int(reset.group(1)) + 1)
    return 2 ** attempt


def hub_search_url(term: str) -> str:
    """Build the only Hub query surface relevant to a local GGUF intake."""
    query = urllib.parse.urlencode({
        "search": term,
        "filter": "gguf",
        "sort": "lastModified",
        "direction": "-1",
        "limit": "100",
        "full": "true",
    })
    return f"https://huggingface.co/api/models?{query}"


@dataclass(frozen=True)
class IntakeRecord:
    repo_id: str
    created_at: str | None
    license_id: str | None
    gguf_files: tuple[str, ...]
    verdict: str
    reason: str | None
    policy_tier: str = "commercial"
    license_evidence: str | None = None

    def json(self) -> dict:
        value = asdict(self) | {"gguf_files": list(self.gguf_files)}
        # Current commercial receipts use the original record shape.  The new
        # research tier must carry the additional evidence fields explicitly.
        if self.policy_tier == "commercial":
            value.pop("policy_tier")
            value.pop("license_evidence")
        return value


def _parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def _timestamp_text(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _license_details(model: dict) -> tuple[str | None, str | None]:
    card_data = model.get("cardData") or {}
    value = card_data.get("license")
    if isinstance(value, str) and value.strip():
        return value.strip().lower(), "card_data"
    for tag in model.get("tags") or []:
        if isinstance(tag, str) and tag.lower().startswith("license:"):
            return tag.split(":", 1)[1].strip().lower() or None, "tag"
    return None, None


def _license_id(model: dict) -> str | None:
    """Compatibility accessor for existing callers and tests."""
    return _license_details(model)[0]


def _gguf_files(model: dict) -> tuple[str, ...]:
    names = {
        sibling.get("rfilename")
        for sibling in model.get("siblings") or []
        if isinstance(sibling, dict)
        and isinstance(sibling.get("rfilename"), str)
        and sibling["rfilename"].lower().endswith(".gguf")
    }
    return tuple(sorted(names))


def _record(model: dict, cutoff: datetime, *, tier: str = "commercial") -> IntakeRecord:
    repo_id = str(model.get("id") or model.get("modelId") or "")
    created = _parse_timestamp(model.get("createdAt"))
    license_id, license_evidence = _license_details(model)
    gguf_files = _gguf_files(model)
    if not repo_id:
        return IntakeRecord("", _timestamp_text(created), license_id, gguf_files,
                            "exclude", "missing_repo_id", tier, license_evidence)
    if created is None:
        return IntakeRecord(repo_id, None, license_id, gguf_files, "exclude", "missing_created_at",
                            tier, license_evidence)
    if created < cutoff:
        return IntakeRecord(repo_id, _timestamp_text(created), license_id, gguf_files,
                            "exclude", "created_before_90_day_window", tier, license_evidence)
    verdict, reason = classify_license(license_id, tier)
    if verdict != "admit":
        return IntakeRecord(repo_id, _timestamp_text(created), license_id, gguf_files,
                            verdict, reason, tier, license_evidence)
    if not gguf_files:
        return IntakeRecord(repo_id, _timestamp_text(created), license_id, gguf_files,
                            "exclude", "no_ollama_compatible_gguf", tier, license_evidence)
    return IntakeRecord(repo_id, _timestamp_text(created), license_id, gguf_files,
                        "admit", None, tier, license_evidence)


def build_manifest(fetch_json: list[dict], now: datetime, *, tier: str = "commercial") -> dict:
    """Classify a Hub response without performing network I/O.

    The output keeps rejects alongside admissions so a rerun cannot silently
    shrink the reviewed population.
    """
    now = now.astimezone(timezone.utc)
    cutoff = now - timedelta(days=90)
    unique: dict[str, dict] = {}
    for model in fetch_json:
        repo_id = str(model.get("id") or model.get("modelId") or "")
        if repo_id and repo_id not in unique:
            unique[repo_id] = model
    # Validate the requested policy even when the search population is empty.
    classify_license(None, tier)
    candidates = [_record(model, cutoff, tier=tier).json() for _, model in sorted(unique.items())]
    return {
        "schema_version": 2,
        "policy_tier": tier,
        "generated_at": _timestamp_text(now),
        "window_start": _timestamp_text(cutoff),
        "candidates": candidates,
        "admitted": [record for record in candidates if record["verdict"] == "admit"],
        "excluded": [record for record in candidates if record["verdict"] == "exclude"],
        "search_receipt": {},
    }


def collect_search_pages(fetch_page, *, search_terms=SEARCH_TERMS,
                         max_pages_per_term: int = 20) -> tuple[list[dict], dict]:
    """Collect a bounded cursor walk supplied by the HTTP-facing adapter."""
    if max_pages_per_term < 1:
        raise ValueError("max_pages_per_term must be positive")
    models: list[dict] = []
    searches: list[dict] = []
    for term in search_terms:
        cursor = None
        raw_models = 0
        pages = 0
        while pages < max_pages_per_term:
            page_models, next_cursor = fetch_page(term, cursor)
            models.extend(page_models)
            raw_models += len(page_models)
            pages += 1
            cursor = next_cursor
            if cursor is None:
                break
        searches.append({
            "term": term,
            "pages": pages,
            "raw_models": raw_models,
            "cursor_exhausted": cursor is None,
        })
    return models, {
        "search_terms": list(search_terms),
        "max_pages_per_term": max_pages_per_term,
        "searches": searches,
    }


def build_live_manifest(now: datetime, *, fetch_page, fetch_detail,
                        search_terms=SEARCH_TERMS, max_pages_per_term: int = 20,
                        tier: str = "commercial") -> dict:
    """Build a reviewed population from search summaries plus model detail pages."""
    summaries, receipt = collect_search_pages(
        fetch_page, search_terms=search_terms, max_pages_per_term=max_pages_per_term,
    )
    cutoff = now.astimezone(timezone.utc) - timedelta(days=90)
    unique: dict[str, dict] = {}
    for summary in summaries:
        repo_id = str(summary.get("id") or summary.get("modelId") or "")
        if repo_id and repo_id not in unique:
            unique[repo_id] = summary

    detailed: list[dict] = []
    detail_requests = 0
    for repo_id, summary in sorted(unique.items()):
        created = _parse_timestamp(summary.get("createdAt"))
        if created is not None and created >= cutoff:
            detail = dict(fetch_detail(repo_id) or {})
            detail_requests += 1
            detail.setdefault("id", repo_id)
            detail.setdefault("createdAt", summary.get("createdAt"))
            detailed.append(detail)
        else:
            detailed.append(summary)
    manifest = build_manifest(detailed, now, tier=tier)
    manifest["search_receipt"] = receipt | {
        "unique_search_models": len(unique),
        "detail_requests": detail_requests,
    }
    return manifest


def write_manifest(path: Path, manifest: dict) -> None:
    """Replace a receipt atomically so a killed discovery cannot look complete."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


class HuggingFaceHub:
    """Minimal, retrying adapter for the public Hugging Face model API."""

    base_url = "https://huggingface.co/api/models"

    def __init__(self, *, timeout: int = 45, retries: int = 16):
        self.timeout = timeout
        self.retries = retries

    def _get_json(self, url: str) -> tuple[object, str | None]:
        last_error: Exception | None = None
        for attempt in range(self.retries):
            try:
                headers = {"User-Agent": "local-ai-farm-intake/1"}
                token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                request = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    payload = json.loads(response.read())
                    return payload, response.headers.get("Link")
            except urllib.error.HTTPError as error:
                last_error = error
                if error.code not in (429, 500, 502, 503, 504) or attempt + 1 == self.retries:
                    raise
            except urllib.error.URLError as error:
                last_error = error
                if attempt + 1 == self.retries:
                    raise
            time.sleep(hub_retry_delay(last_error, attempt=attempt))
        raise RuntimeError(f"Hub request failed: {last_error}")

    @staticmethod
    def _next_link(link_header: str | None) -> str | None:
        if not link_header:
            return None
        match = re.search(r"<([^>]+)>;\s*rel=\"next\"", link_header)
        return match.group(1) if match else None

    def fetch_page(self, term: str, cursor: str | None) -> tuple[list[dict], str | None]:
        if cursor:
            url = cursor
        else:
            url = hub_search_url(term)
        payload, link_header = self._get_json(url)
        if not isinstance(payload, list):
            raise ValueError("Hugging Face model search returned a non-list payload")
        return [item for item in payload if isinstance(item, dict)], self._next_link(link_header)

    def fetch_detail(self, repo_id: str) -> dict:
        path = urllib.parse.quote(repo_id, safe="/")
        payload, _ = self._get_json(f"{self.base_url}/{path}")
        if not isinstance(payload, dict):
            raise ValueError(f"Hugging Face detail for {repo_id} returned a non-object payload")
        return payload


def discover_current_models(now: datetime | None = None, *, max_pages_per_term: int = 20,
                            search_terms=SEARCH_TERMS, tier: str = "commercial") -> dict:
    """Perform the bounded public-Hub survey used by the operator CLI."""
    hub = HuggingFaceHub()
    now = now or datetime.now(timezone.utc)
    return build_live_manifest(
        now, fetch_page=hub.fetch_page, fetch_detail=hub.fetch_detail,
        search_terms=search_terms, max_pages_per_term=max_pages_per_term, tier=tier,
    )
