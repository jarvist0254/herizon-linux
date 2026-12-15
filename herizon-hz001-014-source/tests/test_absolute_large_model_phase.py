def test_absolute_commercial_source_binds_existing_and_large_receipts_without_duplicates():
    """A fresh absolute tournament must bind the large-model evidence into its commercial source."""
    from scripts.run_absolute_large_model_phase import build_absolute_commercial_source

    base_selection = {
        "selection_manifest_hash": "sha256:base-selection",
        "admitted": [{"repo_id": "base-4b", "size_class": "4B"}],
    }
    base_footprints = {
        "selection_manifest_hash": "sha256:base-footprints",
        "candidates": {"base-4b": {"resident_admitted": True}},
    }
    large_selection = {
        "selection_manifest_hash": "sha256:large-selection",
        "admitted": [{"repo_id": "large-27b", "size_class": "27B"}],
    }
    large_footprints = {
        "selection_manifest_hash": "sha256:large-footprints",
        "candidates": {"large-27b": {"resident_admitted": True}},
    }

    selection, footprints = build_absolute_commercial_source(
        base_selection, base_footprints, large_selection, large_footprints,
    )

    assert [entry["repo_id"] for entry in selection["admitted"]] == ["base-4b", "large-27b"]
    assert set(footprints["candidates"]) == {"base-4b", "large-27b"}
    assert selection["selection_manifest_hash"].startswith("sha256:")
    assert selection["selection_manifest_hash"] == footprints["selection_manifest_hash"]
    assert selection["selection_manifest_hash"] not in {
        "sha256:base-selection", "sha256:large-selection",
    }


def test_absolute_research_source_binds_existing_and_real_34b_receipts_without_duplicates():
    """The final research tier must retain the separately measured 34B recipe candidate."""
    from scripts.run_absolute_large_model_phase import build_absolute_research_source

    base_selection = {
        "selection_manifest_hash": "sha256:research-base-selection",
        "admitted": [{"repo_id": "research-7b", "size_class": "7B"}],
    }
    base_footprints = {
        "selection_manifest_hash": "sha256:research-base-footprints",
        "candidates": {"research-7b": {"resident_admitted": True}},
    }
    large_selection = {
        "selection_manifest_hash": "sha256:research-34b-selection",
        "admitted": [{"repo_id": "research-34b", "size_class": "34B"}],
    }
    large_footprints = {
        "selection_manifest_hash": "sha256:research-34b-footprints",
        "candidates": {"research-34b": {"resident_admitted": True}},
    }

    selection, footprints = build_absolute_research_source(
        base_selection, base_footprints, large_selection, large_footprints,
    )

    assert [entry["repo_id"] for entry in selection["admitted"]] == ["research-7b", "research-34b"]
    assert set(footprints["candidates"]) == {"research-7b", "research-34b"}
    assert selection["selection_manifest_hash"] == footprints["selection_manifest_hash"]
    assert selection["selection_manifest_hash"] not in {
        "sha256:research-base-selection", "sha256:research-34b-selection",
    }


def test_large_selection_excludes_old_or_noncommercial_hub_candidates():
    """Large candidates must satisfy the same fresh commercial gate before pulling."""
    from datetime import datetime, timezone

    from scripts.run_absolute_large_model_phase import (
        LARGE_CANDIDATES,
        build_large_selection_from_details,
    )

    now = datetime(2026, 9, 1, tzinfo=timezone.utc)
    first, second, third, fourth = LARGE_CANDIDATES
    selection = build_large_selection_from_details([
        {
            "id": first["repo_id"],
            "createdAt": "2026-08-30T12:00:00Z",
            "cardData": {"license": "mit"},
            "siblings": [{"rfilename": first["gguf_file"]}],
        },
        {
            "id": second["repo_id"],
            "createdAt": "2026-05-01T12:00:00Z",
            "cardData": {"license": "apache-2.0"},
            "siblings": [{"rfilename": second["gguf_file"]}],
        },
        {
            "id": third["repo_id"],
            "createdAt": "2026-08-14T16:42:13Z",
            "cardData": {"license": "apache-2.0"},
            "siblings": [{"rfilename": third["gguf_file"]}],
        },
        {
            "id": fourth["repo_id"],
            "createdAt": "2026-08-14T16:42:13Z",
            "cardData": {"license": "apache-2.0"},
            "siblings": [{"rfilename": fourth["gguf_file"]}],
        },
    ], now=now)

    assert selection["policy_tier"] == "commercial"
    assert selection["admitted"] == [
        {**first, "created_at": "2026-08-30T12:00:00Z", "license_id": "mit"},
        {**third, "created_at": "2026-08-14T16:42:13Z", "license_id": "apache-2.0"},
    ]
    assert selection["excluded"] == [
        {
            **second,
            "created_at": "2026-05-01T12:00:00Z",
            "license_id": "apache-2.0",
            "reason": "created_before_90_day_window",
        },
        {
            **fourth,
            "created_at": "2026-08-14T16:42:13Z",
            "license_id": "apache-2.0",
            "reason": "published_gguf_exceeds_13700_mib_working_budget",
        },
    ]


def test_research_large_selection_retains_real_34b_that_is_too_old_for_commercial():
    """The research lane may measure a real 34B GGUF without weakening the commercial gate."""
    from datetime import datetime, timezone

    from scripts.run_absolute_large_model_phase import (
        RESEARCH_LARGE_CANDIDATES,
        build_research_large_selection_from_details,
    )

    candidate = RESEARCH_LARGE_CANDIDATES[0]
    selection = build_research_large_selection_from_details([{
        "id": candidate["repo_id"],
        "createdAt": "2025-07-25T13:08:09Z",
        "cardData": {"license": "apache-2.0"},
        "siblings": [{"rfilename": candidate["gguf_file"]}],
    }], now=datetime(2026, 9, 1, tzinfo=timezone.utc))

    assert selection["policy_tier"] == "research"
    assert selection["freshness_policy"] == "research_historical_allowed"
    assert selection["admitted"] == [{
        **candidate,
        "created_at": "2025-07-25T13:08:09Z",
        "license_id": "apache-2.0",
    }]
    assert selection["excluded"] == []


def test_large_measurement_candidates_include_the_declared_real_34b_research_recipe():
    """A 34B receipt is not sufficient unless the measurement stage will pull it."""
    from scripts.run_absolute_large_model_phase import large_measurement_candidates

    candidates = large_measurement_candidates()

    assert any(candidate["size_class"] == "34B" for candidate in candidates)
    assert {candidate["repo_id"] for candidate in candidates} >= {
        "peculiar-ragdoll/Tiel-Coder-35B-A3B-GGUF",
        "mradermacher/Qwen3.6-27B-A3B-CoderX-GGUF",
        "mradermacher/Mistral-Devstral-2507-CODER-Brainstorm20x-34B-i1-GGUF",
    }


def test_fresh_qwen_38_27b_is_declared_but_not_misrepresented_as_16k_resident():
    """Fresh licensing cannot override the published file-size residency preflight."""
    from datetime import datetime, timezone

    from scripts.run_absolute_large_model_phase import LARGE_CANDIDATES, build_large_selection_from_details

    candidate = next(item for item in LARGE_CANDIDATES
                     if item["repo_id"] == "Terathox-Coder/Qwen3.8-27B-MTP-GGUF")
    selection = build_large_selection_from_details([{
        "id": candidate["repo_id"],
        "createdAt": "2026-08-14T16:42:13Z",
        "cardData": {"license": "apache-2.0"},
        "siblings": [{"rfilename": candidate["gguf_file"]}],
    }], now=datetime(2026, 9, 1, tzinfo=timezone.utc))

    assert candidate["size_class"] == "27B"
    assert candidate not in [{key: value for key, value in entry.items()
                             if key in candidate} for entry in selection["admitted"]]
    assert next(entry for entry in selection["excluded"]
                if entry["repo_id"] == candidate["repo_id"])["reason"] == (
        "published_gguf_exceeds_13700_mib_working_budget"
    )


def test_base_qwen_38_q3_s_is_a_fresh_commercial_candidate_for_real_16k_measurement():
    """The smaller unmodified Qwen 3.8 Q3 is distinct from the disqualified Q4 fork."""
    from scripts.run_absolute_large_model_phase import LARGE_CANDIDATES

    qwen38 = [candidate for candidate in LARGE_CANDIDATES
              if candidate["repo_id"] == "mradermacher/Qwen3.8-27B-GGUF"]

    assert qwen38 == [{
        "repo_id": "mradermacher/Qwen3.8-27B-GGUF",
        "gguf_file": "Qwen3.8-27B.Q3_K_S.gguf",
        "published_gguf_bytes": 12_256_536_288,
        "size_class": "27B",
        "role": "coding",
    }]


def test_qwen_38_q4_is_excluded_before_pull_when_published_weights_exceed_16k_budget():
    """A 15.7-GiB GGUF cannot be called fully resident on a 13.7-GiB working budget."""
    from datetime import datetime, timezone

    from scripts.run_absolute_large_model_phase import LARGE_CANDIDATES, build_large_selection_from_details

    candidate = next(item for item in LARGE_CANDIDATES
                     if item["repo_id"] == "Terathox-Coder/Qwen3.8-27B-MTP-GGUF")
    selection = build_large_selection_from_details([{
        "id": candidate["repo_id"],
        "createdAt": "2026-08-14T16:42:13Z",
        "cardData": {"license": "apache-2.0"},
        "siblings": [{"rfilename": candidate["gguf_file"]}],
    }], now=datetime(2026, 9, 1, tzinfo=timezone.utc))

    assert selection["admitted"] == []
    qwen_exclusion = next(entry for entry in selection["excluded"]
                          if entry["repo_id"] == candidate["repo_id"])
    assert qwen_exclusion == {
        **candidate,
        "created_at": "2026-08-14T16:42:13Z",
        "license_id": "apache-2.0",
        "reason": "published_gguf_exceeds_13700_mib_working_budget",
    }


def test_collect_research_large_selection_fetches_each_declared_real_34b_candidate():
    """The research receipt must use fresh Hub detail for its declared candidate."""
    from datetime import datetime, timezone

    from scripts.run_absolute_large_model_phase import (
        RESEARCH_LARGE_CANDIDATES,
        collect_research_large_selection,
    )

    candidate = RESEARCH_LARGE_CANDIDATES[0]
    fetched: list[str] = []

    def fetch_detail(repo_id: str) -> dict:
        fetched.append(repo_id)
        return {
            "id": repo_id,
            "createdAt": "2025-07-25T13:08:09Z",
            "cardData": {"license": "apache-2.0"},
            "siblings": [{"rfilename": candidate["gguf_file"]}],
        }

    selection = collect_research_large_selection(
        now=datetime(2026, 9, 1, tzinfo=timezone.utc), fetch_detail=fetch_detail,
    )

    assert fetched == [candidate["repo_id"]]
    assert [entry["repo_id"] for entry in selection["admitted"]] == [candidate["repo_id"]]


def test_pull_plan_is_scoped_to_the_declared_tier_candidates():
    """Tier-specific footprints must never be built from a silently mixed pull plan."""
    from scripts.run_absolute_large_model_phase import RESEARCH_LARGE_CANDIDATES, _plan

    plan = _plan(RESEARCH_LARGE_CANDIDATES)

    assert [item["manifest_id"] for item in plan] == [RESEARCH_LARGE_CANDIDATES[0]["repo_id"]]
    assert plan[0]["gguf_file"] == RESEARCH_LARGE_CANDIDATES[0]["gguf_file"]


def test_configure_hub_token_loads_only_the_hugging_face_token(tmp_path, monkeypatch):
    """The deferred WSL phase must use the approved local token without leaking other dotenv values."""
    from scripts.run_absolute_large_model_phase import configure_hub_token

    dotenv = tmp_path / ".env"
    dotenv.write_text("OTHER_SECRET=do-not-load\nHF_TOKEN=hf_local_test_token\n", encoding="utf-8")
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGING_FACE_HUB_TOKEN", raising=False)
    monkeypatch.delenv("OTHER_SECRET", raising=False)

    assert configure_hub_token(dotenv) is True
    assert __import__("os").environ["HF_TOKEN"] == "hf_local_test_token"
    assert "OTHER_SECRET" not in __import__("os").environ
