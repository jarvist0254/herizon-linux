import hashlib
import json
from pathlib import Path

import pytest

from li.model_assets import ModelAssets
from scripts.export_os_models import export


def training_fixture(root):
    semantic, grounded = root/'semantic', root/'grounded'
    semantic.mkdir(); grounded.mkdir()
    semantic_files = {}
    for relative in ModelAssets.REQUIRED['semantic']:
        actual = 'checkpoints/best-test/model.safetensors' if relative == 'model.safetensors' else relative
        path=semantic/actual; path.parent.mkdir(parents=True,exist_ok=True); path.write_bytes(b'{}')
        semantic_files[actual]=hashlib.sha256(b'{}').hexdigest()
    result=semantic/'RESULT.json'
    result.write_text(json.dumps(dict(config_sha256=semantic_files['config.json'],
                                    checkpoint_sha256=semantic_files['checkpoints/best-test/model.safetensors'])))
    semantic_files['RESULT.json']=hashlib.sha256(result.read_bytes()).hexdigest()
    (semantic/'INFERENCE_BUNDLE.json').write_text(json.dumps(dict(schema='herizon-semantic-bundle-v1',files=semantic_files)))
    (semantic/'BEST_CHECKPOINT.json').write_text(json.dumps(dict(directory='checkpoints/best-test')))
    grounded_files={}
    for relative in ModelAssets.REQUIRED['grounded']:
        path=grounded/'checkpoints/best-test'/relative; path.parent.mkdir(parents=True,exist_ok=True); path.write_bytes(b'{}')
        grounded_files[relative]=hashlib.sha256(b'{}').hexdigest()
    (grounded/'BEST_CHECKPOINT.json').write_text(json.dumps(dict(directory='checkpoints/best-test',files=grounded_files)))
    return semantic,grounded


@pytest.mark.parametrize('component',['semantic','grounded'])
@pytest.mark.parametrize('relative',['../../escaped.txt','/outside.txt','C:/outside.txt','extra.pkl'])
def test_export_preflights_all_inputs_before_any_copy(tmp_path,monkeypatch,component,relative):
    semantic,grounded=training_fixture(tmp_path)
    selected=semantic if component=='semantic' else grounded
    manifest=selected/('INFERENCE_BUNDLE.json' if component=='semantic' else 'BEST_CHECKPOINT.json')
    data=json.loads(manifest.read_text()); data['files'][relative]=hashlib.sha256(b'{}').hexdigest()
    manifest.write_text(json.dumps(data))
    sentinel=tmp_path/'escaped.txt'; sentinel.write_text('preserve me')
    import shutil
    copies=[]; original=shutil.copyfile
    def spy(source,destination):
        copies.append(destination); return original(source,destination)
    monkeypatch.setattr(shutil,'copyfile',spy)
    with pytest.raises((ValueError,OSError)):
        export(semantic,grounded,tmp_path/'output')
    assert copies == []
    assert sentinel.read_text() == 'preserve me'
    assert not (tmp_path/'output').exists()


def test_selected_export_remains_portable(tmp_path):
    semantic,grounded=training_fixture(tmp_path)
    export(semantic,grounded,tmp_path/'output')
    assets=ModelAssets.load(tmp_path/'output/registry.json')
    assert assets.verify('semantic').name == 'semantic'
    assert assets.verify('grounded').name == 'grounded'
