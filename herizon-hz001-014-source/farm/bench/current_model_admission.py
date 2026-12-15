"""Strict 16GB residency gate for current-intake footprint receipts."""
from __future__ import annotations


WORKING_LIMIT_MIB = 13_700
REQUIRED_CONTEXT = "16384"


def resident_admission(by_context: dict[str, dict]) -> dict:
    """Return the durable decision for the required 16K working measurement."""
    observation = by_context.get(REQUIRED_CONTEXT)
    if observation is None:
        return {"resident_admitted": False, "reason": "missing_16k_measurement"}
    status = observation.get("status")
    if status == "OFFLOAD_SILENT":
        return {"resident_admitted": False, "reason": "offload_silent_at_16k"}
    if status != "OK":
        return {"resident_admitted": False, "reason": "context_error_at_16k"}
    # `measure_models.Measurement` serializes `working_vram_mib`.  Retain the
    # older key only for historical fixtures/receipts, never as a zero-value
    # fallback that would admit an over-budget live observation.
    working_peak = observation.get("working_vram_mib")
    if working_peak is None:
        working_peak = observation.get("working_mib")
    if (working_peak or 0) > WORKING_LIMIT_MIB:
        return {"resident_admitted": False, "reason": "working_peak_over_13700_mib"}
    return {"resident_admitted": True, "reason": None}
