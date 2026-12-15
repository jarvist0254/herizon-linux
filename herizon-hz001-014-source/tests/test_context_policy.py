"""Catch unsafe window promotion and inconsistent byte/token reservations."""
import pytest


def test_window_promotion_requires_matching_artifact_and_live_validation():
    from li.context_policy import resolve_profile
    profile = {"model": "tag", "digest": "abc", "context_tokens": 32768,
               "output_tokens": 4096, "status": "validated", "evidence": "capacity.json"}
    selected = resolve_profile(profile, model="tag", digest="abc", native_context=131072)
    assert selected.context_tokens == 32768
    for changed in ({**profile, "digest": "old"}, {**profile, "status": "metadata_only"},
                    {**profile, "evidence": ""}, {**profile, "context_tokens": 262144}):
        with pytest.raises(ValueError):
            resolve_profile(changed, model="tag", digest="abc", native_context=131072)


def test_profile_rejects_boolean_context_and_output_consuming_input():
    from li.context_policy import resolve_profile
    profile = {"model": "tag", "digest": "abc", "context_tokens": 32768,
               "output_tokens": 4096, "status": "validated", "evidence": "capacity.json"}
    for changed in ({**profile, "context_tokens": True}, {**profile, "output_tokens": 32768}):
        with pytest.raises(ValueError):
            resolve_profile(changed, model="tag", digest="abc", native_context=131072)


def test_conservative_estimator_does_not_treat_unicode_or_code_as_one_token():
    from li.context_policy import text_token_bound
    assert text_token_bound("漢" * 100) == 300
    assert text_token_bound("a+=b;" * 100) == 500
    assert text_token_bound("") == 0


def test_budget_reserves_output_and_margin_before_evidence():
    from li.context_policy import allocate_budget
    budget = allocate_budget(32768, 4096, required_input_tokens=10000)
    assert budget.input_limit + budget.output_tokens + budget.margin_tokens == 32768
    assert budget.evidence_tokens <= budget.input_limit - 10000
    assert budget.evidence_byte_limit == budget.evidence_tokens
    assert budget.evidence_byte_limit > 8000
    with pytest.raises(ValueError, match="required input"):
        allocate_budget(32768, 4096, required_input_tokens=30000)


def test_evidence_remains_bounded_at_large_windows_and_small_windows_stay_usable():
    from li.context_policy import allocate_budget
    large = allocate_budget(262144, 8192, required_input_tokens=100)
    small = allocate_budget(4096, 1024, required_input_tokens=100)
    assert large.evidence_byte_limit <= 65536
    assert 0 < small.evidence_byte_limit < small.input_limit
    assert small.output_tokens == 1024


def test_required_system_and_query_leave_no_fictional_evidence_capacity():
    from li.context_policy import allocate_budget
    budget = allocate_budget(4096, 1024, required_input_tokens=2816)
    assert budget.margin_tokens == 256
    assert budget.evidence_tokens == 0
