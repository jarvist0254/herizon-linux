def _candidate(*, admitted=True, static4=3000, activation=300):
    return {
        "resident_admitted": admitted,
        "by_context": {
            str(context): {"status": "OK", "static_vram_mib": static4 + (context // 4096 - 1) * 100,
                           "activation_mib": activation}
            for context in (4096, 8192, 16384, 32768)
        },
    }


def _selection(*entries):
    return {"admitted": list(entries)}


def test_profile_builder_emits_all_required_real_layouts_from_distinct_resident_slots():
    """A matrix is invalid if any named recipe is silently omitted or substitutes a seat."""
    from farm.bench.current_profiles import build_profiles

    selection = _selection(
        {"repo_id": "small-a", "size_class": "4B", "role": "coding"},
        {"repo_id": "small-b", "size_class": "4B", "role": "agent"},
        {"repo_id": "small-c", "size_class": "4B", "role": "agent"},
        {"repo_id": "seven-a", "size_class": "7B", "role": "coding"},
        {"repo_id": "seven-b", "size_class": "7B", "role": "coding"},
    )
    footprints = {
        "selection_manifest_hash": "sha256:fresh",
        "candidates": {
            "small-a": _candidate(), "small-b": _candidate(), "small-c": _candidate(),
            "seven-a": _candidate(static4=5000), "seven-b": _candidate(static4=5000),
        },
    }

    actual = build_profiles(selection, footprints, budget_mib=13_700)
    profiles = {profile["id"]: profile for profile in actual["profiles"]}

    for profile_id in ("parallel_3x4b", "parallel_2x7b", "parallel_7b_4b_4b",
                       "sequential_7b_4b_4b", "hybrid_7b_4b_4b", "tdr_single_7b"):
        assert profiles[profile_id]["status"] == "ready"
    assert len(set(profiles["parallel_3x4b"]["slots"].values())) == 3
    assert len(set(profiles["parallel_2x7b"]["slots"].values())) == 2
    assert profiles["parallel_7b_4b_4b"]["context"] < 32768
    assert actual["selection_manifest_hash"] == "sha256:fresh"


def test_profile_builder_records_a_required_layout_exclusion_without_a_smaller_substitute():
    """Missing a third 4B candidate must exclude 3x4B, never change the topology."""
    from farm.bench.current_profiles import build_profiles

    selection = _selection(
        {"repo_id": "small-a", "size_class": "4B", "role": "coding"},
        {"repo_id": "small-b", "size_class": "4B", "role": "agent"},
        {"repo_id": "seven-a", "size_class": "7B", "role": "coding"},
        {"repo_id": "seven-b", "size_class": "7B", "role": "coding"},
    )
    footprints = {"candidates": {key: _candidate(static4=5000 if key.startswith("seven") else 3000)
                                  for key in ("small-a", "small-b", "seven-a", "seven-b")}}

    rendered = build_profiles(selection, footprints)["profiles"]
    assert len({profile["id"] for profile in rendered}) == len(rendered)
    profiles = {profile["id"]: profile for profile in rendered}

    assert profiles["parallel_3x4b"] == {
        "id": "parallel_3x4b",
        "kind": "3x4b",
        "status": "excluded",
        "exclude_reason": "requires_3_distinct_resident_4b_candidates; found_2",
    }


def test_combined_profiles_bind_both_source_receipts_and_preserve_license_tiers():
    """A final tournament must not silently merge commercial and research inputs."""
    from farm.bench.current_profiles import build_combined_profiles

    commercial_selection = _selection(
        {"repo_id": "commercial-small", "size_class": "4B", "role": "coding"},
        {"repo_id": "commercial-small-2", "size_class": "4B", "role": "agent"},
        {"repo_id": "commercial-small-3", "size_class": "4B", "role": "agent"},
        {"repo_id": "commercial-seven", "size_class": "7B", "role": "coding"},
        {"repo_id": "commercial-seven-2", "size_class": "7B", "role": "coding"},
    )
    commercial_footprints = {
        "selection_manifest_hash": "sha256:commercial-receipt",
        "candidates": {
            key: _candidate(static4=5000 if "seven" in key else 3000)
            for key in ("commercial-small", "commercial-small-2", "commercial-small-3",
                        "commercial-seven", "commercial-seven-2")
        },
    }
    research_selection = _selection(
        {"repo_id": "research-single", "size_class": "12B", "role": "coding"},
    )
    research_footprints = {
        "selection_manifest_hash": "sha256:research-receipt",
        "candidates": {"research-single": _candidate(static4=9000)},
    }

    actual = build_combined_profiles([
        ("commercial", commercial_selection, commercial_footprints),
        ("research", research_selection, research_footprints),
    ])

    assert actual["input_manifest_hashes"] == [
        {"policy_tier": "commercial", "selection_manifest_hash": "sha256:commercial-receipt"},
        {"policy_tier": "research", "selection_manifest_hash": "sha256:research-receipt"},
    ]
    assert actual["selection_manifest_hash"] == actual["combined_manifest_hash"]
    profiles = {profile["id"]: profile for profile in actual["profiles"]}
    assert profiles["single::research-single"]["slot_policy_tiers"] == {"worker": "research"}


def test_combined_footprints_bind_both_source_receipts_to_the_combined_hash():
    """The final runner needs one candidate receipt matching the combined profiles."""
    from farm.bench.current_profiles import build_combined_footprints

    commercial = {
        "selection_manifest_hash": "sha256:commercial-receipt",
        "candidates": {"commercial": _candidate()},
    }
    research = {
        "selection_manifest_hash": "sha256:research-receipt",
        "candidates": {"research": _candidate(static4=9000)},
    }

    actual = build_combined_footprints([
        ("commercial", commercial),
        ("research", research),
    ])

    assert actual["selection_manifest_hash"] == actual["combined_manifest_hash"]
    assert actual["input_manifest_hashes"] == [
        {"policy_tier": "commercial", "selection_manifest_hash": "sha256:commercial-receipt"},
        {"policy_tier": "research", "selection_manifest_hash": "sha256:research-receipt"},
    ]
    assert actual["candidates"]["commercial"]["policy_tier"] == "commercial"
    assert actual["candidates"]["research"]["policy_tier"] == "research"
