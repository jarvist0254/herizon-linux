"""Shared research tool contracts (U12–U15 foundation): evidence + adapters offline-safe."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from li.research.evidence import EvidenceRecord, cite_evidence_records
from li.research.tools import NetworkState, ResearchTools, ResearchToolResult
from li.research.gemini_adapter import GeminiAdapter, GEMINI_PREFERRED_ROUTE, GEMINI_CLI_FORBIDDEN
from li.research.grok_adapter import GrokAdapter


# ---------------------------------------------------------------------------
# EvidenceRecord
# ---------------------------------------------------------------------------
def test_evidence_record_required_fields_and_hash_format():
    raw = "snippet body"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    rec = EvidenceRecord(
        url="https://example.com/a",
        path=None,
        title="Example A",
        retrieved_time="2026-09-06T12:00:00Z",
        content_hash=f"sha256:{digest}",
        extract=raw,
        method="fetch_page",
        access_status="ok",
        published_time="2026-01-01T00:00:00Z",
    )
    assert rec.url.endswith("/a")
    assert rec.path is None
    assert rec.title == "Example A"
    assert rec.content_hash.startswith("sha256:")
    assert rec.method == "fetch_page"
    assert rec.access_status == "ok"
    d = rec.as_dict()
    assert set(d) >= {
        "url",
        "path",
        "title",
        "retrieved_time",
        "content_hash",
        "extract",
        "method",
        "access_status",
    }


def test_evidence_record_local_path_without_url():
    rec = EvidenceRecord(
        url=None,
        path=r"E:\docs\note.md",
        title="note.md",
        retrieved_time="2026-09-06T12:00:00Z",
        content_hash="sha256:" + ("ab" * 32),
        extract="local only",
        method="read_local_source",
        access_status="ok",
    )
    assert rec.source_ref == r"E:\docs\note.md"
    assert rec.as_dict()["path"] == r"E:\docs\note.md"


# ---------------------------------------------------------------------------
# Typed operations — offline / fail-closed network paths
# ---------------------------------------------------------------------------
def test_search_web_offline_returns_typed_unavailable_without_network(tmp_path: Path):
    tools = ResearchTools(
        probe=lambda timeout_s: False,
        probe_timeout_s=0.05,
        approved_roots=(tmp_path,),
    )
    tools.refresh_network_state()
    result = tools.search_web("quantum lattice filters")
    assert isinstance(result, ResearchToolResult)
    assert result.operation == "search_web"
    assert result.ok is False
    assert result.access_status in {"offline", "unavailable"}
    assert result.records == ()
    assert result.network_state is NetworkState.OFFLINE


def test_fetch_page_offline_does_not_attempt_http(monkeypatch, tmp_path: Path):
    def forbidden(*_a, **_k):
        raise AssertionError("HTTP must not run offline")

    tools = ResearchTools(
        probe=lambda timeout_s: False,
        probe_timeout_s=0.05,
        approved_roots=(tmp_path,),
        http_get=forbidden,
    )
    tools.refresh_network_state()
    result = tools.fetch_page("https://example.com/page")
    assert result.ok is False
    assert result.access_status in {"offline", "unavailable"}
    assert result.operation == "fetch_page"
    assert len(result.records) == 1
    assert result.records[0].url == "https://example.com/page"
    assert result.records[0].access_status in {"offline", "unavailable"}


def test_fetch_page_online_with_injected_transport_builds_evidence():
    body = b"<html><title>Alpha Doc</title><body><p>Cited paragraph one.</p></body></html>"

    def http_get(url: str, timeout_s: float):
        assert url.startswith("https://")
        return 200, {"content-type": "text/html"}, body

    tools = ResearchTools(
        probe=lambda timeout_s: True,
        probe_timeout_s=0.2,
        http_get=http_get,
    )
    tools.refresh_network_state()
    result = tools.fetch_page("https://example.com/alpha")
    assert result.ok is True
    assert result.access_status == "ok"
    rec = result.records[0]
    assert rec.title == "Alpha Doc"
    assert "Cited paragraph one" in rec.extract
    assert rec.content_hash.startswith("sha256:")
    assert rec.method == "fetch_page"
    assert rec.retrieved_time.endswith("Z") or "T" in rec.retrieved_time


def test_extract_document_from_local_html(tmp_path: Path):
    html = tmp_path / "report.html"
    html.write_text(
        "<html><head><title>Report</title></head>"
        "<body><h1>Report</h1><p>Finding: 42 widgets.</p></body></html>",
        encoding="utf-8",
    )
    tools = ResearchTools(probe=lambda t: False, approved_roots=(tmp_path,))
    result = tools.extract_document(html)
    assert result.ok is True
    rec = result.records[0]
    assert rec.method == "extract_document"
    assert rec.title == "Report"
    assert "42 widgets" in rec.extract
    assert rec.path == str(html.resolve())
    assert rec.access_status == "ok"


def test_read_local_source_respects_approved_roots(tmp_path: Path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    good = allowed / "a.txt"
    good.write_text("inside root content", encoding="utf-8")
    bad = outside / "b.txt"
    bad.write_text("should not open", encoding="utf-8")

    tools = ResearchTools(probe=lambda t: False, approved_roots=(allowed,))
    ok = tools.read_local_source(good)
    assert ok.access_status == "ok"
    assert "inside root" in ok.extract

    denied = tools.read_local_source(bad)
    assert denied.access_status in {"unavailable", "denied", "NOT_CHECKED"}
    assert "should not open" not in (denied.extract or "")


def test_read_local_source_missing_file_is_unavailable(tmp_path: Path):
    tools = ResearchTools(probe=lambda t: False, approved_roots=(tmp_path,))
    rec = tools.read_local_source(tmp_path / "nope.md")
    assert rec.access_status in {"unavailable", "missing", "NOT_CHECKED"}


def test_cite_evidence_formats_stable_citations():
    records = (
        EvidenceRecord(
            url="https://example.com/one",
            path=None,
            title="One",
            retrieved_time="2026-09-06T10:00:00Z",
            content_hash="sha256:" + ("11" * 32),
            extract="first claim",
            method="fetch_page",
            access_status="ok",
        ),
        EvidenceRecord(
            url=None,
            path="/tmp/local.md",
            title="local.md",
            retrieved_time="2026-09-06T10:01:00Z",
            content_hash="sha256:" + ("22" * 32),
            extract="second claim",
            method="read_local_source",
            access_status="ok",
        ),
    )
    tools = ResearchTools(probe=lambda t: False)
    cites = tools.cite_evidence(records)
    assert len(cites) == 2
    assert cites[0]["index"] == 1
    assert cites[0]["title"] == "One"
    assert cites[0]["url"] == "https://example.com/one"
    assert cites[0]["retrieved_time"] == "2026-09-06T10:00:00Z"
    assert cites[1]["path"] == "/tmp/local.md"
    # helper matches tools.cite_evidence shape
    assert cite_evidence_records(records)[0]["content_hash"].startswith("sha256:")


def test_cite_evidence_skips_non_ok_without_claiming_access():
    records = (
        EvidenceRecord(
            url="https://paywall.example/x",
            path=None,
            title="Paywalled",
            retrieved_time="2026-09-06T10:00:00Z",
            content_hash="sha256:" + ("00" * 32),
            extract="",
            method="fetch_page",
            access_status="unavailable",
        ),
    )
    cites = ResearchTools(probe=lambda t: False).cite_evidence(records, include_unavailable=True)
    assert cites[0]["access_status"] == "unavailable"
    assert cites[0]["title"] == "Paywalled"


def test_search_web_online_with_stub_provider_returns_records():
    def search_provider(query: str, timeout_s: float):
        return [
            {
                "url": "https://example.com/r1",
                "title": "R1",
                "snippet": f"About {query}",
            }
        ]

    tools = ResearchTools(
        probe=lambda t: True,
        search_provider=search_provider,
    )
    tools.refresh_network_state()
    result = tools.search_web("widgets")
    assert result.ok is True
    assert result.records[0].method == "search_web"
    assert "widgets" in result.records[0].extract
    # snippets alone are labeled as search snippets, not full-page proof
    assert result.records[0].access_status in {"ok", "snippet_only"}


# ---------------------------------------------------------------------------
# Gemini adapter — AGY preferred, CLI forbidden, fail-closed
# ---------------------------------------------------------------------------
def test_gemini_adapter_defaults_to_not_checked_and_forbids_cli():
    adapter = GeminiAdapter()
    assert GEMINI_CLI_FORBIDDEN is True
    assert GEMINI_PREFERRED_ROUTE == "AGY"
    snap = adapter.authentication_status()
    assert snap["status"] == "NOT_CHECKED"
    assert snap["preferred_route"] == "AGY"
    assert snap["gemini_cli"] == "forbidden"
    assert snap["invoked"] is False
    # no secrets in status payload
    blob = json.dumps(snap).lower()
    assert "token" not in blob or snap.get("token") in (None, "NOT_CHECKED", "absent")
    assert "password" not in blob


def test_gemini_adapter_request_fail_closed_without_agy_envelope():
    adapter = GeminiAdapter()
    result = adapter.request_adjudication(
        objective="resolve contradiction",
        evidence_refs=("ev-1",),
        authorized_agy_envelope=None,
    )
    assert result["status"] == "NOT_CHECKED"
    assert result["invoked"] is False
    assert result["completed"] is False
    assert "AGY" in result["reason"] or "envelope" in result["reason"].lower()


def test_gemini_adapter_accepts_authorized_agy_envelope_marker_only():
    """With an authorized AGY envelope reference, status may leave NOT_CHECKED
    for the envelope-bound route — still without calling Gemini CLI or printing secrets.
    """
    adapter = GeminiAdapter()
    envelope = {
        "route": "AGY",
        "authorized": True,
        "task_id": "LIPILOT-TEST-001",
        "model_request": "gemini-3.8-flash-medium",
    }
    result = adapter.request_adjudication(
        objective="bounded review",
        evidence_refs=("hash:abc",),
        authorized_agy_envelope=envelope,
    )
    # Still fail-closed on actual provider call in this foundation slice:
    # envelope acknowledged, but no paid/CLI invocation performed here.
    assert result["preferred_route"] == "AGY"
    assert result["gemini_cli"] == "forbidden"
    assert result["invoked"] is False
    assert result["status"] in {"NOT_CHECKED", "envelope_accepted_pending_dispatch"}
    assert "secret" not in json.dumps(result).lower()


# ---------------------------------------------------------------------------
# Grok adapter — env presence only, redacted, no API call
# ---------------------------------------------------------------------------
def test_grok_adapter_absent_key_is_not_checked(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    adapter = GrokAdapter()
    snap = adapter.authentication_status()
    assert snap["status"] == "NOT_CHECKED"
    assert snap["credential_present"] is False
    assert snap["invoked"] is False
    assert "XAI_API_KEY" not in str(snap.get("value", ""))


def test_grok_adapter_present_key_redacts_length_and_prefix(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-TESTSECRETVALUE0099")
    adapter = GrokAdapter()
    snap = adapter.authentication_status()
    assert snap["credential_present"] is True
    assert snap["status"] in {"present_unvalidated", "NOT_CHECKED"}
    # redaction: never full key
    blob = json.dumps(snap)
    assert "TESTSECRETVALUE0099" not in blob
    assert "xai-TESTSECRETVALUE0099" not in blob
    red = snap["credential_ref"]
    assert red["env"] == "XAI_API_KEY"
    assert red["length"] == len("xai-TESTSECRETVALUE0099")
    assert red["prefix"].startswith("xai-")
    assert len(red["prefix"]) <= 8
    assert snap["invoked"] is False
    # still must not call the network
    result = adapter.validate_identity()
    assert result["invoked"] is False
    assert result["status"] in {"NOT_CHECKED", "present_unvalidated"}
    assert result.get("api_called") is False


def test_grok_adapter_does_not_dump_environ(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-ABCDEFGH123456")
    monkeypatch.setenv("UNRELATED_SECRET", "should-never-appear")
    adapter = GrokAdapter()
    snap = adapter.authentication_status()
    blob = json.dumps(snap)
    assert "UNRELATED_SECRET" not in blob
    assert "should-never-appear" not in blob
    assert "os.environ" not in blob


def test_package_exports():
    import li.research as research

    assert hasattr(research, "EvidenceRecord")
    assert hasattr(research, "ResearchTools")
    assert hasattr(research, "GeminiAdapter")
    assert hasattr(research, "GrokAdapter")
    assert hasattr(research, "NetworkState")
