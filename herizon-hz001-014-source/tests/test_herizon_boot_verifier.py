import copy
import pytest
from tools.herizon_boot_verify import validate_report


def valid_report():
    return {"state": "PASS", "source_inputs_sha256": "a" * 64, "firmware": "bios",
            "interfaces": ["lo"], "live_boot": True, "container_detected": False,
            "selftest": {"state": "PASS", "passed": 10, "total": 10},
            "retrieval": {"state": "AVAILABLE", "citations": [{"path": "/opt/herizon/knowledge/guide.md", "start": 1, "end": 8, "sha256": "b" * 64}]},
            "preview": {"state": "PREPARED"},
            "file_inspection": {"state": "VERIFIED", "execution": {"receipts": [{"verification": "PASS", "effect_state": "observed"}]}},
            "system_inspection": {"state": "VERIFIED", "execution": {"receipts": [{"verification": "PASS", "effect_state": "observed"}]}},
            "unknown": {"exit_code": 2, "state": "REFUSED"},
            "citations_checked": True, "receipt_files_checked": True,
            "status": {"version": "1.0.1-dev", "heads": {"trained_models_loaded": 0}}}


def test_boot_verifier_rejects_missing_and_claim_only_success():
    for report in ({}, {"state": "PASS"}):
        with pytest.raises(ValueError):
            validate_report(report, "a" * 64, "bios")


@pytest.mark.parametrize("field,value", [
    ("interfaces", ["lo", "eth0"]), ("source_inputs_sha256", "c" * 64),
    ("firmware", "efi"), ("live_boot", False), ("citations_checked", False),
    ("container_detected", True),
    ("receipt_files_checked", False), ("selftest", {"state": "PASS", "passed": 9, "total": 10}),
    ("unknown", {"exit_code": 0, "state": "REFUSED"}),
    ("file_inspection", {"state": "VERIFIED", "execution": {"receipts": []}}),
])
def test_boot_verifier_checks_required_evidence(field, value):
    report = valid_report()
    report[field] = value
    with pytest.raises(ValueError):
        validate_report(report, "a" * 64, "bios")


def test_boot_verifier_accepts_complete_bounded_evidence():
    validate_report(valid_report(), "a" * 64, "bios")
