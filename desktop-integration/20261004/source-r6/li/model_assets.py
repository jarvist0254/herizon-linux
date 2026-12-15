"""Portable, allowlisted model assets. No ML dependency or network access."""
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def relative_path(value):
    if not isinstance(value, str) or not value or '\\' in value or ':' in value:
        raise ValueError('invalid model asset path')
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {'..', '.'} for part in value.split('/')):
        raise ValueError('invalid model asset path')
    return path


class ModelAssets:
    REQUIRED = {
        'semantic': {'config.json', 'encoder_config/config.json', 'model.safetensors',
                     'tokenizer/tokenizer.json', 'tokenizer/tokenizer_config.json',
                     'tokenizer/special_tokens_map.json', 'tokenizer/vocab.txt'},
        'grounded': {'config.json', 'generation_config.json', 'model.safetensors',
                     'tokenizer.json', 'tokenizer_config.json', 'special_tokens_map.json',
                     'merges.txt', 'vocab.json'},
    }

    @classmethod
    def load(cls, registry):
        registry = Path(registry).expanduser().resolve(strict=True)
        if registry.stat().st_size > 131072:
            raise ValueError('model registry exceeds bound')
        data = json.loads(registry.read_text(encoding='utf-8'))
        if not isinstance(data,dict) or data.get('schema') != 'herizon-os-models-v1' or data.get('qualification') != 'development_only':
            raise ValueError('unsupported model registry')
        components = data.get('components', {})
        if not isinstance(components,dict) or set(components) != set(cls.REQUIRED):
            raise ValueError('required model components missing')
        for name, component in components.items():
            if not isinstance(component,dict) or 'path' not in component or not isinstance(component.get('files'),dict):
                raise ValueError('invalid model component schema')
            relative_path(component['path'])
            files = component['files']
            if not cls.REQUIRED[name].issubset(files) or len(files) > 32:
                raise ValueError('required inference assets missing')
            for relative, expected in files.items():
                relative_path(relative)
                if not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected):
                    raise ValueError('invalid model digest')
                asset = registry.parent / component['path'] / relative
                if not asset.resolve(strict=True).is_relative_to(registry.parent) or not asset.is_file():
                    raise ValueError('required model asset path unavailable')
        obj = cls()
        obj.registry, obj.data = registry, data
        obj.verified = set()
        return obj

    def verify(self, name):
        component = self.data['components'][name]
        root = self.registry.parent
        folder = root.joinpath(component['path']).resolve(strict=True)
        if not folder.is_relative_to(root) or folder.is_symlink():
            raise ValueError('model component path outside bundle')
        for relative, expected in component['files'].items():
            original = folder / relative
            path = original.resolve(strict=True)
            if not path.is_relative_to(folder) or original.is_symlink():
                raise ValueError('model asset path outside bundle')
            if not path.is_file() or path.stat().st_size > 600_000_000 or digest(path) != expected:
                raise ValueError('model asset digest mismatch: ' + relative)
        self.verified.add(name)
        return folder


def registry_path(explicit=None):
    return Path(explicit or os.environ.get('HERIZON_MODELS', '/opt/herizon/models/registry.json'))
