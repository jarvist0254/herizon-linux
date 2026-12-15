import hashlib
import json
from pathlib import Path

import pytest

from li.model_assets import ModelAssets


def fixture_registry(tmp_path):
    components = {}
    for name, paths in ModelAssets.REQUIRED.items():
        files = {}
        for relative in paths:
            path = tmp_path / name / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'{}')
            files[relative] = hashlib.sha256(b'{}').hexdigest()
        components[name] = dict(path=name, files=files)
    registry = tmp_path / 'registry.json'
    registry.write_text(json.dumps(dict(schema='herizon-os-models-v1', components=components,
                                       qualification='development_only')))
    return registry


def test_valid_assets_and_corrupt_weight_fail_closed(tmp_path):
    registry = fixture_registry(tmp_path)
    assets = ModelAssets.load(registry)
    assert assets.verify('semantic').name == 'semantic'
    (tmp_path / 'semantic/model.safetensors').write_bytes(b'corrupt')
    with pytest.raises(ValueError, match='digest'):
        assets.verify('semantic')


@pytest.mark.parametrize('relative', ['../outside', '/tmp/other', 'C:/private', 'a\\b'])
def test_manifest_paths_cannot_escape(tmp_path, relative):
    registry = fixture_registry(tmp_path)
    value = json.loads(registry.read_text())
    value['components']['semantic']['files'][relative] = '0' * 64
    registry.write_text(json.dumps(value))
    with pytest.raises(ValueError, match='path'):
        ModelAssets.load(registry)


def test_manifest_cannot_omit_required_asset(tmp_path):
    registry = fixture_registry(tmp_path)
    value = json.loads(registry.read_text())
    del value['components']['grounded']['files']['tokenizer.json']
    registry.write_text(json.dumps(value))
    with pytest.raises(ValueError, match='required'):
        ModelAssets.load(registry)


def test_missing_required_file_is_not_advertised_as_available(tmp_path):
    registry = fixture_registry(tmp_path)
    (tmp_path / 'grounded/model.safetensors').unlink()
    with pytest.raises((ValueError, OSError)):
        ModelAssets.load(registry)


@pytest.mark.parametrize('value',[[],None,dict(schema='herizon-os-models-v1',qualification='development_only',components=[]),
                                  dict(schema='herizon-os-models-v1',qualification='development_only',components={'semantic':[], 'grounded':[]})])
def test_malformed_registry_is_a_controlled_unavailability(tmp_path,value):
    registry=tmp_path/'registry.json'; registry.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        ModelAssets.load(registry)


def test_assets_do_not_follow_external_symlink(tmp_path):
    registry = fixture_registry(tmp_path)
    external = tmp_path.parent / (tmp_path.name + '-external')
    external.write_bytes(b'{}')
    target = tmp_path / 'semantic/model.safetensors'
    target.unlink()
    try:
        target.symlink_to(external)
    except OSError:
        pytest.skip('host symlink privilege unavailable')
    with pytest.raises(ValueError, match='path'):
        ModelAssets.load(registry).verify('semantic')


def test_fixed_prompt_rejects_truncation():
    from li.model_inference import grounded_prompt
    class Tokenizer:
        def encode(self, text, **kwargs):
            return list(text)
    short = grounded_prompt(Tokenizer(), 'x', 'y')
    assert short
    with pytest.raises(ValueError, match='budget'):
        grounded_prompt(Tokenizer(), 'x', 'a' * 400)
