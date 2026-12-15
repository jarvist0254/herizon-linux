import pytest
from scripts.rethreshold_os_route_head import select_threshold


def row(label, prediction, score, truncated=False):
    return {"label": label, "prediction": prediction, "score": score, "input_truncated": truncated}


def test_threshold_maximizes_validation_coverage_at_required_accuracy():
    values = [row("a", "a", .41), row("b", "wrong", .60), row("c", "c", .78), row("d", "d", .99)]
    selected = select_threshold(values, minimum_accuracy=.90)
    assert selected == {"threshold": .78, "coverage": .5, "accuracy": 1.0, "admitted": 2}


def test_threshold_uses_lowest_value_when_candidate_metrics_tie():
    values = [row("a", "a", .25), row("b", "b", .25), row("c", "c", .91)]
    assert select_threshold(values) == {"threshold": 0.0, "coverage": 1.0, "accuracy": 1.0, "admitted": 3}


def test_truncated_validation_samples_never_count_as_candidates():
    values = [row("a", "a", .25, truncated=True), row("b", "wrong", .50), row("c", "c", .91)]
    assert select_threshold(values, minimum_accuracy=.9) == {
        "threshold": .91, "coverage": 1/3, "accuracy": 1.0, "admitted": 1}


def test_fails_if_no_threshold_reaches_minimum_selective_accuracy():
    values = [row("a", "wrong", .2), row("b", "wrong", .3)]
    with pytest.raises(ValueError, match="no validation threshold"):
        select_threshold(values, minimum_accuracy=.9)


def test_threshold_rejects_empty_validation_rows():
    with pytest.raises(ValueError, match="empty"):
        select_threshold([])

