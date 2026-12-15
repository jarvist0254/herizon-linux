import pytest


def _row(arm, task, *, success=True, partial=1.0, wall=10.0, vram=4000,
         timeout=False, manifest="sha256:final", harness="sha256:harness"):
    return {
        "arm": arm,
        "task": task,
        "repeat": 1,
        "num_ctx": 32768,
        "vram_state": "dirty",
        "status": "done",
        "ctx_outcome": "OK",
        "vram_shared": False,
        "success": success,
        "partial": partial,
        "wall_s": wall,
        "vram_peak_mib": vram,
        "selection_manifest_hash": manifest,
        "harness_git_sha_or_hash": harness,
        "notes": {"timeout": timeout},
    }


def _profiles():
    return {
        "selection_manifest_hash": "sha256:final",
        "profiles": [
            {"id": "commercial", "status": "ready",
             "context": 32768,
             "slot_policy_tiers": {"worker": "commercial"}},
            {"id": "research", "status": "ready",
             "context": 32768,
             "slot_policy_tiers": {"worker": "research"}},
        ],
    }


def _config():
    return {
        "selection_manifest_hash": "sha256:final",
        "arms": [
            {"id": "current::commercial", "profile_id": "commercial"},
            {"id": "current::research", "profile_id": "research"},
        ],
    }


def test_finalize_requires_complete_clean_cartesian_coverage():
    from scripts.finalize_final_tournament import validate_rows

    rows = [_row("current::commercial", "t1"), _row("current::research", "t1")]
    with pytest.raises(ValueError, match="coverage"):
        validate_rows(rows, _profiles(), _config(), ["t1", "t2"])


def test_finalize_refuses_mixed_harness_or_manifest_or_offload():
    from scripts.finalize_final_tournament import validate_rows

    rows = [_row("current::commercial", "t1"), _row("current::research", "t1")]
    rows[1]["harness_git_sha_or_hash"] = "sha256:other"
    with pytest.raises(ValueError, match="harness"):
        validate_rows(rows, _profiles(), _config(), ["t1"])
    rows[1]["harness_git_sha_or_hash"] = "sha256:harness"
    rows[1]["ctx_outcome"] = "OFFLOAD_SILENT"
    with pytest.raises(ValueError, match="context"):
        validate_rows(rows, _profiles(), _config(), ["t1"])


def test_finalize_excludes_a_profile_that_overflowed_its_maximum_context():
    from scripts.finalize_final_tournament import select_winners, validate_rows

    rows = [
        _row("current::commercial", "t1", success=True),
        _row("current::research", "t1", success=True),
    ]
    rows[1]["ctx_outcome"] = "CTX_OVERFLOW"

    validate_rows(rows, _profiles(), _config(), ["t1"])
    actual = select_winners(rows, _profiles(), _config())

    assert actual["overall"]["profile_id"] == "commercial"
    assert actual["ineligible_profiles"] == [{
        "profile_id": "research", "reason": "non_ok_context_outcomes:CTX_OVERFLOW",
    }]


def test_finalize_selects_quality_first_and_emits_commercial_alternative():
    from scripts.finalize_final_tournament import select_winners

    rows = [
        _row("current::commercial", "t1", success=True, wall=5),
        _row("current::commercial", "t2", success=False, partial=.8, wall=5),
        _row("current::research", "t1", success=True, wall=40),
        _row("current::research", "t2", success=True, wall=40),
    ]

    actual = select_winners(rows, _profiles(), _config())

    assert actual["overall"]["profile_id"] == "research"
    assert actual["overall"]["policy_tiers"] == ["research"]
    assert actual["commercial_alternative"]["profile_id"] == "commercial"
    assert actual["selection_order"] == [
        "successes_desc", "partial_sum_desc", "timeouts_asc", "wall_s_sum_asc",
        "vram_peak_mib_mean_asc", "profile_id_asc",
    ]
