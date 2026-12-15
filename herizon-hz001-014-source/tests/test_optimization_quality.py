import pytest


def test_clamp_quality_checks_real_boundaries_not_just_function_name():
    from scripts.optimization_quality import validate_clamp
    good = 'def clamp(value, lower, upper):\n    if lower > upper: raise ValueError("reversed")\n    return max(lower, min(value, upper))'
    assert validate_clamp(good)["functional_pass"] is True
    assert validate_clamp('def clamp(value, lower, upper):\n    return value')["functional_pass"] is False


@pytest.mark.parametrize("body", ['return open("private")', 'while True: pass', 'return clamp(value, lower, upper)'])
def test_quality_checker_refuses_unsafe_or_unbounded_generated_code(body):
    from scripts.optimization_quality import validate_clamp
    result = validate_clamp("def clamp(value, lower, upper):\n    " + body)
    assert result["status"] == "NOT_CHECKED_UNSUPPORTED_SYNTAX"
