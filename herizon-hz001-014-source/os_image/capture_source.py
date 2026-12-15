"""Capture current bounded Python/curated document inputs, including live work."""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from li.model_assets import digest

# Disposable guest-builder operations are tooling, not installed product inputs.
# Leave the originals in the worktree; only exclude these exact relative paths.
NON_PRODUCT_INSTALLED_HELPERS = frozenset({
    'enable_build_vm_ssh.sh', 'prepare_vm_builder.sh', 'extend_catalog.py',
})


BUILDER_CONTEXT_FILES = (
    'herizon-archive-keyring.asc',
    'herizon-logo.svg',
    'herizon-wallpaper-official.png',
)


def _release_version(source):
    branding = source / 'os_image/installed/calamares/branding/herizon/branding.desc'
    if not branding.is_file() or branding.is_symlink():
        raise ValueError('builder source requires a regular Calamares branding.desc with release version')
    text = branding.read_text(encoding='utf-8')
    matches = re.findall(r'(?m)^\s*version:\s*([0-9][A-Za-z0-9.+~:-]*)\s*$', text)
    if len(matches) != 1:
        raise ValueError('builder source requires exactly one candidate release version in branding.desc')
    return matches[0]


def _builder_context_files(source, context):
    dockerfile = source / 'os_image/Dockerfile'
    config_paths = [source / 'os_image' / name for name in ('isolinux.cfg', 'grub.cfg', 'grub-early.cfg')]
    if dockerfile.is_file() and context is None:
        raise ValueError('Docker builder source requires the explicit build context assets')
    if context is None:
        return None, []
    context_path = Path(context)
    if context_path.is_symlink():
        raise ValueError('builder build context may not be a symlink')
    context_path = context_path.resolve(strict=True)
    if not context_path.is_dir():
        raise ValueError('builder build context must be a directory')
    children = list(context_path.iterdir())
    if {path.name for path in children} != set(BUILDER_CONTEXT_FILES) or len(children) != len(BUILDER_CONTEXT_FILES):
        raise ValueError('builder build context must contain exactly the three approved public assets')
    selected = []
    for name in BUILDER_CONTEXT_FILES:
        path = context_path / name
        if path.is_symlink() or not path.is_file() or path.resolve(strict=True).parent != context_path:
            raise ValueError(f'builder build context asset is not a regular direct child: {name}')
        raw = path.read_bytes()
        if name == 'herizon-archive-keyring.asc':
            if (b'-----BEGIN PGP PUBLIC KEY BLOCK-----' not in raw
                    or b'-----END PGP PUBLIC KEY BLOCK-----' not in raw
                    or re.search(rb'-----BEGIN (?:PGP )?PRIVATE KEY BLOCK-----', raw)):
                raise ValueError('builder archive key must be an armored public key')
        selected.append((path, Path('builder-context') / name, True))

    if dockerfile.is_file():
        if dockerfile.is_symlink() or any(not path.is_file() or path.is_symlink() for path in config_paths):
            raise ValueError('Docker builder source is missing a regular Dockerfile or boot configuration')
        version = _release_version(source)
        logo = source / 'os_image/installed/calamares/branding/herizon/herizon-logo.svg'
        if not logo.is_file() or logo.is_symlink() or logo.read_bytes() != (context_path / 'herizon-logo.svg').read_bytes():
            raise ValueError('builder logo must match the selected product branding logo')
        for config in config_paths[:2]:
            labels = re.findall(r'Herizon\s+([0-9][A-Za-z0-9.+~:-]*)', config.read_text(encoding='utf-8'))
            if not labels or any(label != version for label in labels):
                raise ValueError('boot menu labels must match the candidate release version')
        selected[:0] = [(dockerfile, Path('os_image/Dockerfile'), False)]
        selected[:0] = [(config, Path('os_image') / config.name, False) for config in config_paths]
        return version, selected
    return None, selected


def capture(source, output, *, build_context=None, source_notices=None,
            source_notices_manifest_sha256=None, source_notices_receipt_sha256=None,
            frozen_app_pack_cache_manifest_sha256=None):
    notice_args = (source_notices, source_notices_manifest_sha256, source_notices_receipt_sha256)
    if any(value is not None for value in notice_args):
        if (not all(value is not None for value in notice_args)
                or any(not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value)
                       for value in notice_args[1:])):
            raise ValueError('notice packet and both SHA-256 pins are required together')
    if (frozen_app_pack_cache_manifest_sha256 is not None
            and (not isinstance(frozen_app_pack_cache_manifest_sha256, str)
                 or not re.fullmatch(r'[0-9a-f]{64}', frozen_app_pack_cache_manifest_sha256))):
        raise ValueError('frozen app-pack cache requires a canonical SHA-256 pin')
    source, output = Path(source).resolve(strict=True), Path(output)
    if output.exists():
        raise FileExistsError('refusing source snapshot overwrite')
    release_version, builder_context = _builder_context_files(source, build_context)
    if output.resolve().is_relative_to(source):
        raise ValueError('source snapshot output must be outside the product source tree')
    if build_context is not None:
        context_root = Path(build_context).resolve(strict=True)
        resolved_output = output.resolve()
        if (resolved_output.is_relative_to(context_root)
                or context_root.is_relative_to(resolved_output)):
            raise ValueError('source snapshot output and builder context must be separate trees')
    output.mkdir(parents=True)
    files = []
    selected = [(p, Path('li') / p.relative_to(source/'li')) for p in (source/'li').rglob('*.py')
                if not p.is_symlink() and '__pycache__' not in p.parts]
    selected += [(p, Path('knowledge')/p.name) for p in (source/'docs/offline').glob('*.md')]
    selected += [(source/'os_image/app_catalog.json', Path('app-packs/catalog.json'))]
    recipe = source / 'os_image/build_iso.sh'
    if recipe.is_file() and not recipe.is_symlink():
        selected += [(recipe, Path('os_image/build_iso.sh'))]
    selected += [(path, relative) for path, relative, _raw_copy in builder_context]
    boot_probe = source / 'os_image/boot_acceptance.py'
    if boot_probe.is_file() and not boot_probe.is_symlink():
        selected += [(boot_probe, Path('os_image/boot_acceptance.py'))]
    pack_preparer = source / 'os_image/prepare_app_packs.sh'
    if pack_preparer.is_file() and not pack_preparer.is_symlink():
        selected += [(pack_preparer, Path('os_image/prepare_app_packs.sh'))]
    if (source / 'LICENSE').is_file():
        selected += [(source / 'LICENSE', Path('LICENSE'))]
    integration = source / 'os_image/installed'
    allowed = {'.py', '.sh', '.bash', '.service', '.socket', '.preset', '.css', '.conf', '.desc', '.desktop', '.policy', '.sources', '.json', '.md', '.svg', '.qml', '.qss', '.patch'}
    selected += [(p, Path('os_image/installed') / p.relative_to(integration))
                 for p in integration.rglob('*')
                 if p.is_file() and not p.is_symlink()
                 and p.relative_to(integration).as_posix() not in NON_PRODUCT_INSTALLED_HELPERS
                 and (p.suffix in allowed or (p.suffix == '.txt' and 'calamares-patch' in p.relative_to(integration).parts))
                 and '__pycache__' not in p.parts]
    raw_copy_paths = {path for path, _relative, raw_copy in builder_context if raw_copy}
    for path, relative in sorted(selected):
        if path not in raw_copy_paths and not path.resolve().is_relative_to(source):
            raise ValueError('source input outside selected workspace')
        destination = output/relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        raw = path.read_bytes()
        # The signed cache pins the raw catalog bytes, including CRLF.
        # Keep source containment independent of byte-preservation policy.
        data = raw if (path in raw_copy_paths or relative.as_posix() == 'app-packs/catalog.json') else raw.replace(b'\r\n', b'\n')
        if re.search(rb'^-----BEGIN (?:PGP PRIVATE KEY BLOCK|(?:[A-Z]+ )*PRIVATE KEY)-----\r?$', data, re.M):
            raise ValueError('Private signing material is not a source input')
        destination.write_bytes(data)
        files.append(dict(path=relative.as_posix(), sha256=digest(destination), bytes=destination.stat().st_size))
    manifest = dict(schema='herizon-source-v1', files=files)
    if release_version is not None:
        manifest['release_version'] = release_version
    if source_notices is not None:
        from os_image.installed.install_source_notices import install_source_notices
        supplement = output / 'source-notice-supplement'
        install_source_notices(source_notices, supplement,
                               source_notices_manifest_sha256, source_notices_receipt_sha256)
        # These are verified byte copies, including ZIP notices. Never normalize
        # them as source text or copy corresponding-source payload archives.
        for path in sorted(supplement.rglob('*')):
            if path.is_file():
                if path.is_symlink():
                    raise ValueError('notice snapshot contains a symlink')
                files.append(dict(path=path.relative_to(output).as_posix(),
                                  sha256=digest(path), bytes=path.stat().st_size))
        manifest['source_notice_supplement'] = dict(
            path='source-notice-supplement', manifest_sha256=source_notices_manifest_sha256,
            assembly_receipt_sha256=source_notices_receipt_sha256)
    if frozen_app_pack_cache_manifest_sha256 is not None:
        manifest['frozen_app_pack_cache'] = dict(manifest_sha256=frozen_app_pack_cache_manifest_sha256)
    files.sort(key=lambda row: row['path'])
    (output/'source-inputs.json').write_bytes((json.dumps(manifest, indent=2)+'\n').encode('utf-8'))
    print(json.dumps(dict(snapshot=str(output), files=len(files), sha256=digest(output/'source-inputs.json'))))


if __name__ == '__main__':
    parser=argparse.ArgumentParser(); parser.add_argument('--source', type=Path, required=True); parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--build-context', type=Path)
    parser.add_argument('--source-notices', type=Path)
    parser.add_argument('--source-notices-manifest-sha256')
    parser.add_argument('--source-notices-receipt-sha256')
    parser.add_argument('--frozen-app-pack-cache-manifest-sha256')
    args=parser.parse_args()
    capture(args.source, args.output, build_context=args.build_context,
            source_notices=args.source_notices,
            source_notices_manifest_sha256=args.source_notices_manifest_sha256,
            source_notices_receipt_sha256=args.source_notices_receipt_sha256,
            frozen_app_pack_cache_manifest_sha256=args.frozen_app_pack_cache_manifest_sha256)
