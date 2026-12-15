def test_resident_admission_requires_an_ok_16k_measurement_under_the_working_limit():
    """An optimistic static footprint would admit an offloaded or over-budget model."""
    from farm.bench.current_model_admission import resident_admission

    assert resident_admission({"16384": {"status": "OK", "working_mib": 13700}}) == {
        "resident_admitted": True,
        "reason": None,
    }
    assert resident_admission({"16384": {"status": "OK", "working_mib": 13701}})["reason"] == "working_peak_over_13700_mib"
    assert resident_admission({"16384": {"status": "OFFLOAD_SILENT", "working_mib": 9000}})["reason"] == "offload_silent_at_16k"
    assert resident_admission({"16384": {"status": "ERROR", "working_mib": None}})["reason"] == "context_error_at_16k"
    assert resident_admission({"8192": {"status": "OK", "working_mib": 9000}})["reason"] == "missing_16k_measurement"


def test_resident_admission_uses_the_live_measurement_working_vram_field():
    """The serialized runner schema must not bypass the 13,700 MiB gate."""
    from farm.bench.current_model_admission import resident_admission

    verdict = resident_admission({"16384": {"status": "OK", "working_vram_mib": 14879}})

    assert verdict == {
        "resident_admitted": False,
        "reason": "working_peak_over_13700_mib",
    }
