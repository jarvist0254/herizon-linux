from datetime import datetime, timezone
import json
import sys
from io import BytesIO
from urllib.parse import parse_qs, urlparse
from urllib.error import HTTPError, URLError


def _hub_model(
    repo_id: str,
    created_at: str,
    *,
    license_id: str | None = "apache-2.0",
    files: tuple[str, ...] = ("model-Q4_K_M.gguf",),
    tags: tuple[str, ...] = (),
) -> dict:
    card_data = {} if license_id is None else {"license": license_id}
    return {
        "id": repo_id,
        "createdAt": created_at,
        "lastModified": "2026-08-30T12:00:00.000Z",
        "tags": list(tags),
        "cardData": card_data,
        "siblings": [{"rfilename": name} for name in files],
    }


def test_intake_keeps_boundary_candidate_once_and_sorts_records():
    """A duplicate or an unsorted search response must not affect the review set."""
    from farm.bench.model_intake import build_manifest

    now = datetime(2026, 8, 31, tzinfo=timezone.utc)
    boundary = _hub_model("zeta/boundary", "2026-06-02T00:00:00.000Z")
    manifest = build_manifest(
        [
            _hub_model("beta/recent", "2026-08-30T12:00:00.000Z"),
            boundary,
            boundary,
            _hub_model("alpha/old", "2026-06-01T23:59:59.000Z"),
        ],
        now,
    )

    assert [record["repo_id"] for record in manifest["candidates"]] == [
        "alpha/old", "beta/recent", "zeta/boundary"
    ]
    assert [record["repo_id"] for record in manifest["admitted"]] == [
        "beta/recent", "zeta/boundary"
    ]
    assert manifest["excluded"] == [
        {
            "repo_id": "alpha/old",
            "created_at": "2026-06-01T23:59:59Z",
            "license_id": "apache-2.0",
            "gguf_files": ["model-Q4_K_M.gguf"],
            "verdict": "exclude",
            "reason": "created_before_90_day_window",
        }
    ]


def test_intake_rejects_noncommercial_or_missing_gguf_with_durable_reasons():
    """Relaxing either gate would make an unpullable or noncommercial model eligible."""
    from farm.bench.model_intake import build_manifest

    manifest = build_manifest(
        [
            _hub_model("vendor/noncommercial", "2026-08-01T00:00:00Z", license_id="cc-by-nc-4.0"),
            _hub_model("vendor/no-gguf", "2026-08-01T00:00:00Z", files=("config.json",)),
            _hub_model(
                "vendor/tag-license",
                "2026-08-01T00:00:00Z",
                license_id=None,
                tags=("license:mit",),
            ),
        ],
        datetime(2026, 8, 31, tzinfo=timezone.utc),
    )

    reasons = {record["repo_id"]: record["reason"] for record in manifest["excluded"]}
    assert reasons == {
        "vendor/no-gguf": "no_ollama_compatible_gguf",
        "vendor/noncommercial": "license_not_commercial",
    }
    assert [record["repo_id"] for record in manifest["admitted"]] == ["vendor/tag-license"]


def test_search_collection_visits_each_code_surface_and_preserves_page_bounds():
    """Dropping a query or silently following unlimited cursors changes the reviewed population."""
    from farm.bench.model_intake import collect_search_pages

    seen = []

    def fetch_page(term: str, cursor: str | None):
        seen.append((term, cursor))
        if term == "code" and cursor is None:
            return [_hub_model("vendor/first", "2026-08-01T00:00:00Z")], "page-2"
        if term == "code" and cursor == "page-2":
            return [_hub_model("vendor/second", "2026-08-02T00:00:00Z")], None
        return [], None

    models, receipt = collect_search_pages(
        fetch_page,
        search_terms=("code", "coder", "software-engineering", "agent"),
        max_pages_per_term=2,
    )

    assert [model["id"] for model in models] == ["vendor/first", "vendor/second"]
    assert seen == [
        ("code", None), ("code", "page-2"), ("coder", None),
        ("software-engineering", None), ("agent", None),
    ]
    assert receipt == {
        "search_terms": ["code", "coder", "software-engineering", "agent"],
        "max_pages_per_term": 2,
        "searches": [
            {"term": "code", "pages": 2, "raw_models": 2, "cursor_exhausted": True},
            {"term": "coder", "pages": 1, "raw_models": 0, "cursor_exhausted": True},
            {"term": "software-engineering", "pages": 1, "raw_models": 0, "cursor_exhausted": True},
            {"term": "agent", "pages": 1, "raw_models": 0, "cursor_exhausted": True},
        ],
    }


def test_live_intake_enriches_recent_models_and_writes_a_complete_atomic_receipt(tmp_path):
    """Without detail enrichment, a Hub search result hides license and GGUF evidence."""
    from farm.bench.model_intake import build_live_manifest, write_manifest

    def fetch_page(term: str, cursor: str | None):
        assert cursor is None
        return [
            {"id": "vendor/recent", "createdAt": "2026-08-01T00:00:00Z"},
            {"id": "vendor/old", "createdAt": "2026-01-01T00:00:00Z"},
        ], None

    requested = []

    def fetch_detail(repo_id: str):
        requested.append(repo_id)
        return _hub_model(repo_id, "2026-08-01T00:00:00Z", license_id="mit")

    manifest = build_live_manifest(
        datetime(2026, 8, 31, tzinfo=timezone.utc),
        fetch_page=fetch_page,
        fetch_detail=fetch_detail,
        search_terms=("code",),
        max_pages_per_term=1,
    )
    output = tmp_path / "current_model_intake.json"
    output.write_text("incomplete")
    write_manifest(output, manifest)

    assert requested == ["vendor/recent"]
    assert json.loads(output.read_text())["admitted"] == [
        {
            "repo_id": "vendor/recent",
            "created_at": "2026-08-01T00:00:00Z",
            "license_id": "mit",
            "gguf_files": ["model-Q4_K_M.gguf"],
            "verdict": "admit",
            "reason": None,
        }
    ]
    assert not (tmp_path / "current_model_intake.json.tmp").exists()


def test_hub_retry_delay_honors_the_server_rate_limit_reset():
    """Retrying a 429 at one- and two-second intervals exhausts retries before the server allows work."""
    from farm.bench.model_intake import hub_retry_delay

    limited = HTTPError(
        "https://huggingface.co/api/models/example", 429, "Too Many Requests",
        {"RateLimit": '"api";r=0;t=192'}, BytesIO(b"rate limited"),
    )

    assert hub_retry_delay(limited, attempt=0) == 193
    assert hub_retry_delay(URLError("temporary DNS failure"), attempt=2) == 4


def test_hub_search_url_requests_the_supported_newest_gguf_surface():
    """A broad text search wastes quota on repositories that can never be pulled by Ollama."""
    from farm.bench.model_intake import hub_search_url

    query = parse_qs(urlparse(hub_search_url("coder")).query)

    assert query == {
        "search": ["coder"], "filter": ["gguf"], "sort": ["lastModified"],
        "direction": ["-1"], "limit": ["100"], "full": ["true"],
    }


def test_research_tier_admits_only_explicit_research_license():
    """A generic/custom license must not become research-eligible by accident."""
    from farm.bench.model_intake import classify_license

    assert classify_license("qwen-research", "research") == ("admit", None)
    assert classify_license("other", "research") == (
        "exclude", "license_not_research_eligible",
    )
    assert classify_license("apache-2.0", "research") == (
        "exclude", "license_not_research_eligible",
    )


def test_research_tier_admits_explicit_community_license_ids():
    """Named upstream community terms are research evidence; generic custom tags are not."""
    from farm.bench.model_intake import classify_license

    assert classify_license("gemma", "research") == ("admit", None)
    assert classify_license("llama3.3", "research") == ("admit", None)
    assert classify_license("other", "research") == (
        "exclude", "license_not_research_eligible",
    )


def test_research_manifest_records_tier_and_license_evidence():
    """The extended policy must make a research grant independently auditable."""
    from farm.bench.model_intake import build_manifest

    manifest = build_manifest(
        [
            _hub_model("vendor/research", "2026-08-01T00:00:00Z", license_id="qwen-research"),
            _hub_model("vendor/commercial", "2026-08-01T00:00:00Z", license_id="apache-2.0"),
        ],
        datetime(2026, 8, 31, tzinfo=timezone.utc),
        tier="research",
    )

    assert manifest["schema_version"] == 2
    assert manifest["policy_tier"] == "research"
    assert manifest["admitted"][0]["repo_id"] == "vendor/research"
    assert manifest["admitted"][0]["license_evidence"] == "card_data"
    assert manifest["excluded"][0]["reason"] == "license_not_research_eligible"


def test_research_cli_defaults_to_an_isolated_receipt(monkeypatch):
    """A research intake command must never overwrite the commercial receipt."""
    from scripts import build_current_model_intake as cli

    seen = {}

    def discover(**kwargs):
        seen.update(kwargs)
        return {
            "admitted": [], "excluded": [],
            "search_receipt": {"unique_search_models": 0, "detail_requests": 0},
        }

    monkeypatch.setattr(cli, "discover_current_models", discover)
    monkeypatch.setattr(cli, "write_manifest", lambda path, manifest: seen.update(output=path))
    monkeypatch.setattr(sys, "argv", ["build_current_model_intake.py", "--tier", "research"])

    assert cli.main() == 0
    assert seen["tier"] == "research"
    assert seen["output"].name == "research_model_intake.json"
