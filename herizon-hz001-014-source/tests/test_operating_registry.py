import hashlib
import json
import pytest


def test_live_admission_excludes_driver_reserved_memory(tmp_path):
    from li.operating_registry import load_operating_profile, validate_operating_residency
    row = fixture_profile(tmp_path)
    profile = load_operating_profile("quality-32k-v1", root=tmp_path)
    with pytest.raises(ValueError, match="1295 MiB"):
        validate_operating_residency(profile, [row],
            {"used_mib": 14700, "total_mib": 16303, "free_mib": 1295})
    with pytest.raises(ValueError, match="NOT_CHECKED"):
        validate_operating_residency(profile, [row], {"used_mib":14000,"total_mib":16303})


def fixture_profile(tmp_path):
    row = {"name": "exact:model", "digest": "a" * 64, "context_length": 32768,
           "size": 1000, "size_vram": 1000}
    sample = {"status": "completed", "quality": {"passed": True, "checks": {"source": True}},
        "exercised_beyond_16k": True, "final": {"done": True, "done_reason": "stop",
        "prompt_eval_count": 24000, "context_budget": {"requested_context": 32768,
        "effective_context": 32768, "output_reserved": 4096}}}
    evidence = {"model": "exact:model", "model_digest": "a" * 64, "status": "passed",
        "requested_context": 32768, "generation_options": {"think": True, "max_tokens": 4096},
        "samples": [{**sample, "variant": 1}, {**sample, "variant": 2}],
        "residency_loaded": [row], "gpu_samples": [{"used_mib": 14000, "total_mib": 16303}]}
    raw = json.dumps(evidence).encode()
    (tmp_path / "receipt.json").write_bytes(raw)
    profile = {"id": "quality-32k-v1", "base_route": "farm/current:legacy-16k",
        "model": "exact:model", "digest": "a" * 64, "native_context": 262144,
        "context_tokens": 32768, "output_tokens": 4096, "think": True,
        "minimum_headroom_mib": 1300, "temperature": 0, "seed": 73,
        "evidence": "receipt.json", "evidence_sha256": hashlib.sha256(raw).hexdigest()}
    (tmp_path / "config").mkdir()
    (tmp_path / "config/operating_profiles_v1.json").write_text(json.dumps({"version": 1, "profiles": [profile]}))
    return row


def test_profile_load_requires_matching_audited_receipt(tmp_path):
    from li.operating_registry import load_operating_profile
    fixture_profile(tmp_path)
    profile = load_operating_profile("quality-32k-v1", root=tmp_path)
    assert profile.context_tokens == 32768 and profile.think is True
    assert profile.output_tokens == 4096
    assert profile.base_route == "farm/current:legacy-16k"
    path = tmp_path / "receipt.json"
    path.write_text(path.read_text().replace('"passed": true', '"passed": false'))
    with pytest.raises(ValueError, match="hash"):
        load_operating_profile("quality-32k-v1", root=tmp_path)


@pytest.mark.parametrize("mutation", ["effective_context", "thinking", "headroom", "completion"])
def test_rehashed_but_inconsistent_profile_evidence_is_refused(tmp_path, mutation):
    from li.operating_registry import load_operating_profile
    fixture_profile(tmp_path)
    evidence = json.loads((tmp_path / "receipt.json").read_text())
    if mutation == "effective_context": evidence["samples"][0]["final"]["context_budget"]["effective_context"] = 16384
    elif mutation == "thinking": evidence["generation_options"]["think"] = False
    elif mutation == "headroom": evidence["gpu_samples"][0]["used_mib"] = 16000
    else: evidence["samples"][0]["final"]["done_reason"] = "length"
    raw = json.dumps(evidence).encode()
    (tmp_path / "receipt.json").write_bytes(raw)
    registry_path = tmp_path / "config/operating_profiles_v1.json"
    registry = json.loads(registry_path.read_text())
    registry["profiles"][0]["evidence_sha256"] = hashlib.sha256(raw).hexdigest()
    registry_path.write_text(json.dumps(registry))
    with pytest.raises(ValueError): load_operating_profile("quality-32k-v1", root=tmp_path)


def test_live_profile_admission_refuses_mismatch_offload_and_foreign_residency(tmp_path):
    from li.operating_registry import load_operating_profile, validate_operating_residency
    row = fixture_profile(tmp_path)
    profile = load_operating_profile("quality-32k-v1", root=tmp_path)
    gpu = {"used_mib": 14000, "total_mib": 16303, "free_mib": 2303}
    assert validate_operating_residency(profile, [row], gpu)["headroom_mib"] == 2303
    for change in ({"context_length": 16384}, {"digest": "b" * 64}, {"size_vram": 999}, {"size": 0}):
        with pytest.raises(ValueError): validate_operating_residency(profile, [{**row, **change}], gpu)
    with pytest.raises(ValueError): validate_operating_residency(profile, [row, {**row, "name": "foreign"}], gpu)
    with pytest.raises(ValueError): validate_operating_residency(profile, [row], None)
    with pytest.raises(ValueError): validate_operating_residency(profile, [row], {"used_mib": 16000, "total_mib": 16303})


def test_bound_operating_recipe_cannot_reuse_legacy_admission(tmp_path, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace
    from farm import config
    from li.operating_registry import load_operating_profile, validate_operating_residency
    from li.operating_profiles import bind_measured_profile
    row = fixture_profile(tmp_path)
    profile = load_operating_profile("quality-32k-v1", root=tmp_path)
    spec = replace(next(iter(config.MODELS.values())), key="fixture-operating", tag=profile.model)
    monkeypatch.setitem(config.MODELS, spec.key, spec)
    legacy = SimpleNamespace(slots={"worker": spec.key}, ctx_override={},
                             _require_fit=lambda: {"legacy_certificate": True})
    observed = [row]
    def admission():
        return validate_operating_residency(profile, observed, {"used_mib": 14000, "total_mib": 16303, "free_mib": 2303})
    operating = bind_measured_profile(legacy, profile, live_admission=admission)
    assert operating.operating_profile == profile
    assert operating._require_fit()["effective_context"] == 32768
    observed.clear()
    with pytest.raises(ValueError): operating._require_fit()
    assert legacy._require_fit() == {"legacy_certificate": True}
    assert legacy.ctx_override == {}


@pytest.mark.parametrize("field,value", [("temperature", 0.7), ("seed", 9)])
def test_profile_cannot_inherit_evidence_for_different_sampling(tmp_path, field, value):
    from li.operating_registry import load_operating_profile
    fixture_profile(tmp_path)
    path = tmp_path / "config/operating_profiles_v1.json"
    registry = json.loads(path.read_text())
    registry["profiles"][0][field] = value
    path.write_text(json.dumps(registry))
    with pytest.raises(ValueError, match="sampling"):
        load_operating_profile("quality-32k-v1", root=tmp_path)


def test_batch_profile_binds_receipt_options_and_requires_actual_free_memory(tmp_path):
    from li.operating_registry import load_operating_profile
    fixture_profile(tmp_path)
    path = tmp_path / 'config/operating_profiles_v1.json'
    registry = json.loads(path.read_text())
    registry['profiles'][0]['num_batch'] = 128
    evidence = json.loads((tmp_path / 'receipt.json').read_text())
    evidence['num_batch'] = 128
    evidence['generation_options'].update(temperature=0, seed=73)
    evidence['gpu_samples'][0]['free_mib'] = 2000

    def publish():
        raw = json.dumps(evidence).encode()
        (tmp_path / 'receipt.json').write_bytes(raw)
        registry['profiles'][0]['evidence_sha256'] = hashlib.sha256(raw).hexdigest()
        path.write_text(json.dumps(registry))

    publish()
    assert load_operating_profile('quality-32k-v1', root=tmp_path).num_batch == 128
    evidence['num_batch'] = 64
    publish()
    with pytest.raises(ValueError, match='batch'):
        load_operating_profile('quality-32k-v1', root=tmp_path)
    evidence['num_batch'] = 128
    del evidence['gpu_samples'][0]['free_mib']
    publish()
    with pytest.raises(ValueError, match='NOT_CHECKED'):
        load_operating_profile('quality-32k-v1', root=tmp_path)
