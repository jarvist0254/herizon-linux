"""Export only the selected 0.6B controller and shared-encoder routing head."""
import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from li.model_assets import digest


def export(assets, route, models, output):
    assets, route, models, output = map(Path, (assets, route, models, output))
    receipt = next(row for row in json.loads((assets/'DOWNLOAD_RECEIPT.json').read_text())
                   if row['name'] == 'Qwen3-0.6B-Q8_0.gguf')
    weight = assets / receipt['name']
    manifest = json.loads((route/'manifest.json').read_text())
    registry = json.loads((models/'registry.json').read_text())
    if digest(weight) != receipt['sha256']:
        raise ValueError('selected controller digest mismatch')
    if manifest['encoder_sha256'] != registry['components']['semantic']['files']['model.safetensors']:
        raise ValueError('route head encoder differs from selected models')
    if manifest['weight_file'] != 'route_head.safetensors' or digest(route/manifest['weight_file']) != manifest['weight_sha256']:
        raise ValueError('route head artifact mismatch')
    if digest(models/'APACHE-2.0.txt') != 'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30':
        raise ValueError('license digest mismatch')
    if output.exists():
        raise FileExistsError('refusing controller bundle overwrite')
    output.mkdir(parents=True)
    shutil.copyfile(weight, output/weight.name)
    shutil.copyfile(models/'APACHE-2.0.txt', output/'APACHE-2.0.txt')
    (output/'route-head').mkdir()
    for name in ('manifest.json', 'route_head.safetensors'):
        shutil.copyfile(route/name, output/'route-head'/name)
    config = dict(schema='herizon-controller-v1', file=weight.name, sha256=receipt['sha256'],
                  source=receipt['source'], revision=receipt['revision'], quantization='Q8_0',
                  default_device='cpu', lazy=True, default_ai_enabled=False,
                  route_head_manifest='route-head/manifest.json',
                  route_head_manifest_sha256=digest(output/'route-head/manifest.json'),
                  qualification='development_only')
    (output/'controller.json').write_text(json.dumps(config, indent=2)+'\n')
    (output/'MODEL_NOTICES.md').write_text(
        '# Selected controller and route head\n\n'
        'Qwen3-0.6B Q8_0 is the unmodified official Qwen GGUF, pinned by controller.json. '
        'Upstream: https://huggingface.co/Qwen/Qwen3-0.6B-GGUF (Apache 2.0).\n\n'
        'The Herizon seven-way route classifier is a modified learned linear head trained '
        'by JE Horizon LLC on authorized synthetic development data. It shares '
        'the selected all-MiniLM-L6-v2 encoder; its manifest binds the exact encoder and head '
        'digests. Source: https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2 '
        '(Apache 2.0). Scores are uncalibrated; qualification is development only.\n\n'
        'APACHE-2.0.txt supplies the upstream license. This bundle does not include training '
        'rows, optimizer state, benchmark comparison models or credentials. llama.cpp runtime '
        'license metadata is retained in its separately installed runtime directory.\n')
    print(json.dumps(dict(bundle=str(output), bytes=sum(p.stat().st_size for p in output.rglob('*') if p.is_file()),
                          manifest_sha256=digest(output/'controller.json'))))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    for name in ('assets', 'route', 'models', 'output'):
        parser.add_argument('--'+name, type=Path, required=True)
    args = parser.parse_args()
    export(args.assets, args.route, args.models, args.output)
