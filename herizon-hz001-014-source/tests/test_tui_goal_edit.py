import pytest

from li.tui_commands import parse_authorized_goal_argument


def test_plain_goal_stays_read_only():
    parsed = parse_authorized_goal_argument("Review calculator")
    assert parsed["objective"] == "Review calculator"
    assert parsed["capabilities"] == ["discover", "read"]
    assert parsed["expected_artifacts"] == []
    assert parsed["checks"] == []
    assert parsed["new_task"] is False


def test_edit_goal_requires_artifact_and_pytest_target():
    parsed = parse_authorized_goal_argument(
        "--edit Fix add --artifact calculator.py --test test_calculator.py"
    )
    assert parsed == {
        "objective": "Fix add",
        "new_task": False,
        "capabilities": ["discover", "read", "write", "test"],
        "expected_artifacts": ["calculator.py"],
        "checks": [{"kind": "pytest", "target": "test_calculator.py"}],
    }
    with pytest.raises(ValueError, match="--edit"):
        parse_authorized_goal_argument("--edit Fix add")
