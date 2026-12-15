"""Regression coverage for the Phase 3 evidence wording."""

from scripts.render_plan import phase3_evidence
from scripts.verify_findings import phase3_row_is_honest


def test_deliberate_detector_probe_is_not_described_as_incidental():
    """The plan must distinguish historic incidental rows from deliberate proof."""
    text = phase3_evidence(
        offload=2,
        truncation_or_overflow=3,
        token_rows=10,
        power_rows=9,
        deliberate_probe=True,
    )

    assert "both detectors fired on purpose" in text
    assert "all INCIDENTAL" not in text


def test_verifier_accepts_a_done_phase3_row_only_with_both_probe_flags():
    """The audit should accept deliberate proof and reject a false green row."""
    receipt = {"offload_detected": True, "truncation_detected": True}
    row = "| 3 — Instrument calibration | ✅ DONE | **both detectors fired on purpose** |"

    assert phase3_row_is_honest(row, receipt)
    assert not phase3_row_is_honest(row, {"offload_detected": True})
