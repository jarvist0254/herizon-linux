"""Export just the selected inference assets, never optimizer states or data."""
import argparse
import json
import shutil
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from li.model_assets import ModelAssets, digest, relative_path


def export(semantic, grounded, output):
    semantic, grounded = (Path(p).resolve(strict=True) for p in (semantic,grounded))
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError('refusing to overwrite model export')
    bundle = json.loads((semantic / 'INFERENCE_BUNDLE.json').read_text())
    pointer = json.loads((semantic / 'BEST_CHECKPOINT.json').read_text())
    gpointer = json.loads((grounded / 'BEST_CHECKPOINT.json').read_text())
    def portable(value):
        if not isinstance(value,str):
            raise ValueError('invalid training asset path')
        return Path(relative_path(value.replace('\\', '/')))
    def checkpoint(root,value):
        relative=portable(value)
        if len(relative.parts)!=2 or relative.parts[0]!='checkpoints' or not relative.parts[1].startswith('best-'):
            raise ValueError('invalid selected checkpoint path')
        folder=(root/relative).resolve(strict=True)
        if not folder.is_relative_to(root/'checkpoints'):
            raise ValueError('selected checkpoint outside owned snapshots')
        return folder,relative
    def source_file(root,relative,expected):
        path=(root/portable(relative)).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file() or digest(path)!=expected:
            raise ValueError('selected inference source containment or digest mismatch')
        return path
    sfolder,srelative=checkpoint(semantic,pointer['directory'])
    gfolder,grelative=checkpoint(grounded,gpointer['directory'])
    weight_relative=(srelative/'model.safetensors').as_posix()
    sem_allowed=(ModelAssets.REQUIRED['semantic']-{'model.safetensors'})|{'RESULT.json',weight_relative}
    normalized={portable(relative).as_posix():expected for relative,expected in bundle['files'].items()}
    if set(normalized)!=sem_allowed or len(normalized)!=len(bundle['files']):
        raise ValueError('semantic manifest contains omitted or non-allowlisted assets')
    gnormalized={portable(relative).as_posix():expected for relative,expected in gpointer['files'].items()}
    if set(gnormalized)!=ModelAssets.REQUIRED['grounded'] or len(gnormalized)!=len(gpointer['files']):
        raise ValueError('grounded manifest contains omitted or non-allowlisted assets')
    sources = {'semantic': {}, 'grounded': {}}
    for relative, expected in normalized.items():
        source=source_file(semantic,relative,expected)
        destination = 'model.safetensors' if relative==weight_relative else relative
        sources['semantic'][destination] = source
    for relative, expected in gnormalized.items():
        sources['grounded'][relative]=source_file(gfolder,relative,expected)
    result=json.loads(sources['semantic']['RESULT.json'].read_text())
    if result['config_sha256']!=normalized['config.json'] or result['checkpoint_sha256']!=normalized[weight_relative]:
        raise ValueError('selected semantic result does not bind exported config/weights')
    notices = Path(__file__).resolve().parent.parent/'os_image'
    notice_names=('MODEL_NOTICES.md','APACHE-2.0.txt')
    if any(not (notices/name).is_file() for name in notice_names):
        raise ValueError('required model notices missing')
    for name,files in sources.items():
        for relative in files:
            if not (output/name/relative).resolve().is_relative_to(output):
                raise ValueError('inference destination outside export root')
    # All paths, digests, allowlists, selected pointers and notices have passed.
    output.mkdir(parents=True)
    data = dict(schema='herizon-os-models-v1', qualification='development_only',
                trained_outputs=13, distinct_parameter_sets=2, unique_parameters=157255174,
                qualification_note='Exposed narrow synthetic OS development benchmark; not independent production qualification. Error missing_target recall 50%.',
                components={})
    for name, files in sources.items():
        hashes = {}
        for relative, source in files.items():
            destination = output / name / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            hashes[relative] = digest(destination)
        data['components'][name] = dict(path=name, files=hashes)
    registry = output / 'registry.json'
    for name in notice_names:
        shutil.copyfile(notices/name, output/name)
    data['notice_files'] = {name:digest(output/name) for name in notice_names}
    registry.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    assets = ModelAssets.load(registry)
    for name in sources:
        assets.verify(name)
    print(json.dumps(dict(registry=str(registry), sha256=digest(registry), outputs=13, verified=True)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--semantic', required=True, type=Path)
    parser.add_argument('--grounded', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    export(args.semantic, args.grounded, args.output)
