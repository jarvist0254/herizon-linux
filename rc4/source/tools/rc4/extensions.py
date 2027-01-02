#!/usr/bin/env python3
"""Rebind the three RC3 development packages to the RC4 native providers.

Run on an isolated Debian amd64 build host with dpkg-deb and readelf. Inputs are
local only. The output is a new UNSIGNED repository: signing, signature
verification, enabling the manifest, integration and guest testing are separate
release-owner steps. Existing Python/application payload bytes are preserved;
only each embedded provenance manifest and Debian package control are changed.
No packaged program, interpreter, wheel, maintainer script or network is run.
"""
from __future__ import annotations

import argparse
import copy
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src/opt/herizon'))
from li import app_pack_sources as sources

EPOCH = 1798848000
DATE = 'Sat, 02 Jan 2027 00:00:00 +0000'
OLD_MANIFEST_SHA256 = '7bc1378d8d72fbc31559a69113bcc7d3cee8758df9975c589d04b25e36707f6f'
OLD_VERSIONS_SHA256 = '8d9e79c15d3f9588f96fe46a4bcee85751e29e42a6db11542bdc3df2904010b4'
PACKAGES = ('aider', 'duckdb', 'platformio-core')
NEW = {
    'libc6': {'version': '2.41-12+deb13u6', 'filename': 'libc6_2.41-12+deb13u6_amd64.deb',
              'sha256': 'e9bb3497fa0def62266ef6300d07ce830ef52d52922352723417d3719ef87f0e',
              'bytes': 2852508},
    'zlib1g': {'version': '1:1.3.dfsg+really1.3.1-1+deb13u1',
               'filename': 'zlib1g_1%3a1.3.dfsg+really1.3.1-1+deb13u1_amd64.deb',
               'sha256': '8c27c342230503b73dfde629642c3b352e87b554e06d60cf58772f236a305ceb',
               'bytes': 88720},
}
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C', 'TZ': 'UTC',
       'SOURCE_DATE_EPOCH': str(EPOCH)}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path, algorithm='sha256'):
    h = hashlib.new(algorithm)
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def checked_file(path, sha, size=None):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), 'missing or unsafe input: ' + str(path))
    require(size is None or path.stat().st_size == size, 'input size differs: ' + str(path))
    require(digest(path) == sha, 'input digest differs: ' + str(path))
    return path


def run(args, *, output=False):
    return subprocess.run([str(x) for x in args], check=True, env=ENV,
                          stdout=subprocess.PIPE if output else None,
                          stderr=subprocess.PIPE, text=True).stdout


def control_fields(path):
    text = run(['dpkg-deb', '-f', path, 'Package', 'Version', 'Architecture'], output=True)
    fields = dict(line.split(': ', 1) for line in text.splitlines() if ': ' in line)
    require(set(fields) == {'Package', 'Version', 'Architecture'}, 'malformed Debian control fields')
    return fields


def provider_inputs(input_dir, lock_path, manifest):
    """Validate exact original and newly signed-index-pinned provider archives."""
    root = Path(input_dir)
    lock = json.loads(Path(lock_path).read_bytes())
    old = {}
    for row in manifest['packages']:
        for dep in row['python_plan']['system_dependencies']:
            name = dep['package']
            identity = (dep['version'], dep['architecture'], dep['sha256'], dep['bytes'])
            require(name not in old or old[name] == identity, 'conflicting original provider pin: ' + name)
            old[name] = identity
    require(set(old) == {'gcc-14-base', 'libc6', 'libcrypt1', 'libgcc-s1', 'libstdc++6', 'python3.13', 'zlib1g'},
            'unexpected original provider set')
    files = {}
    for name, (version, arch, sha, size) in old.items():
        candidates = list((root / 'baseline').glob(name + '_*.deb'))
        require(len(candidates) == 1, 'missing or ambiguous baseline provider: ' + name)
        path = checked_file(candidates[0], sha, size)
        require(control_fields(path) == {'Package': name, 'Version': version, 'Architecture': arch},
                'baseline provider identity differs: ' + name)
        files[name] = path
    replacements = {}
    for name, info in NEW.items():
        pin = lock.get('records', {}).get(info['filename'], {})
        require(pin.get('sha256') == info['sha256'] and pin.get('size') == info['bytes'],
                'new provider differs from the RC4 signed-index lock: ' + name)
        path = checked_file(root / 'new' / info['filename'], info['sha256'], info['bytes'])
        require(control_fields(path) == {'Package': name, 'Version': info['version'], 'Architecture': 'amd64'},
                'new provider identity differs: ' + name)
        replacements[name] = path
    return old, files, replacements


def readelf_identity(text):
    """Parse public dynamic symbols and SONAME from GNU readelf output."""
    require(re.search(r'Class:\s+ELF64\b', text) is not None and
            re.search(r'Machine:\s+Advanced Micro Devices X86-64', text) is not None and
            re.search(r'Data:.*little endian', text) is not None,
            'provider library is not little-endian ELF64 amd64')
    names = re.findall(r'\(SONAME\).*?\[(.*?)\]', text)
    require(len(names) == 1, 'provider library has no unique SONAME')
    symbols = set()
    for line in text.splitlines():
        m = re.match(r'^\s*\d+:\s+[0-9a-fA-F]+\s+\d+\s+\S+\s+(?:GLOBAL|WEAK|UNIQUE)\s+'
                     r'(?:DEFAULT|PROTECTED)\s+(\S+)\s+(\S+)', line)
        if m and m.group(1) != 'UND':
            symbols.add(m.group(2).replace('@@', '@'))
    require(symbols, 'provider library has no visible dynamic symbols')
    return names[0], symbols


def compare_library_exports(soname, old_text, new_text):
    old_name, old_symbols = readelf_identity(old_text)
    new_name, new_symbols = readelf_identity(new_text)
    require(old_name == soname == new_name, 'provider SONAME differs: ' + soname)
    missing = sorted(old_symbols - new_symbols)
    require(not missing, 'new provider omits old exported symbols for ' + soname + ': ' + ', '.join(missing[:8]))
    return len(old_symbols)


def verify_native_providers(manifest, old_files, replacements, work):
    """Compare all previously recorded libc/zlib SONAMEs and exported symbols."""
    needed = {name: set() for name in NEW}
    for row in manifest['packages']:
        plans = {d['package']: d for d in row['python_plan']['system_dependencies']}
        for binding in row['python_payload']['native_bindings']:
            provider = binding.get('provided_by', '')
            for name in NEW:
                prefix = 'debian:' + name + '='
                if provider.startswith(prefix):
                    require(name in plans and provider == prefix + plans[name]['version'] and
                            binding.get('loader_visible') is True and
                            binding.get('soname') in plans[name]['provides_shared_libraries'],
                            'original native binding differs from its exact provider plan')
                    needed[name].add(binding['soname'])
    require(all(needed.values()), 'a changed provider has no native binding evidence')
    result = {}
    for name in NEW:
        old_dir, new_dir = work / ('old-' + name), work / ('new-' + name)
        old_dir.mkdir(); new_dir.mkdir()
        run(['dpkg-deb', '-x', old_files[name], old_dir])
        run(['dpkg-deb', '-x', replacements[name], new_dir])
        for soname in sorted(needed[name]):
            require(re.fullmatch(r'[A-Za-z0-9_.+-]+', soname) is not None, 'unsafe SONAME')
            texts = []
            for root in (old_dir, new_dir):
                link = root / 'usr/lib/x86_64-linux-gnu' / soname
                resolved = link.resolve(strict=True)
                require(root.resolve() in resolved.parents and resolved.is_file(),
                        'provider SONAME is not a contained library: ' + soname)
                texts.append(run(['readelf', '--wide', '--file-header', '--dynamic', '--dyn-syms', resolved], output=True))
            result[name + ':' + soname] = compare_library_exports(soname, *texts)
    return result


def input_pins(plan):
    found = {}
    def visit(node):
        if isinstance(node, dict):
            if 'sha256' in node and 'bytes' in node and ('artifact_path' in node or node.get('path')):
                path = node.get('artifact_path', node.get('path'))
                item = {'path': path, 'sha256': node['sha256'], 'bytes': node['bytes']}
                require(path not in found or found[path] == item, 'conflicting plan input: ' + str(path))
                found[path] = item
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)
    visit(plan)
    return [found[path] for path in sorted(found)]


def rebind_record(row):
    """Update the joined provenance while preserving its measured payload files."""
    sources._validate_python_plan_extension(row, row['package'])
    previous = row['version']
    version = previous + '+rc4.1'
    plan = row['python_plan']
    plan['package']['version'] = version
    for dep in plan['system_dependencies']:
        if dep['package'] in NEW:
            item = NEW[dep['package']]
            dep.update(version=item['version'], sha256=item['sha256'], bytes=item['bytes'],
                       artifact_path='debs/' + item['filename'])
    plan_bytes = json.dumps(plan, sort_keys=True, separators=(',', ':')).encode('utf-8')
    plan_hash = hashlib.sha256(plan_bytes).hexdigest()
    pins = sorted(f"{d['package']} (= {d['version']})" for d in plan['system_dependencies'])
    plan_inputs = input_pins(plan)
    payload = row['python_payload']
    payload['package']['version'] = version
    payload.update(plan_sha256=plan_hash, inputs=plan_inputs, depends=pins)
    for binding in payload['native_bindings']:
        for name, info in NEW.items():
            prefix = 'debian:' + name + '='
            if binding['provided_by'].startswith(prefix):
                binding['provided_by'] = prefix + info['version']
    payload['notes'].append('RC4 repack preserves the original application files. The old and new pinned native provider libraries were compared statically for SONAME and exported symbols; guest runtime acceptance remains required.')
    body = json.dumps(payload, sort_keys=True, indent=1).encode('utf-8') + b'\n'
    manifest_hash = hashlib.sha256(body).hexdigest()
    manifest_member = next(m for m in row['members'] if m['path'] == row['payload_manifest_path'])
    manifest_member.update(size=len(body), sha256=manifest_hash)
    installed_bytes = sum(m['size'] for m in row['members'])
    row['payload_summary']['installed_bytes'] = installed_bytes
    row.update(version=version, upstream_version=version, python_plan_sha256=plan_hash,
               plan_sha256=plan_hash, source_sha256=plan_hash, source_bytes=len(plan_bytes),
               source_url='herizon:python-plan:sha256:' + plan_hash, input_pins=plan_inputs,
               dependency_pins=pins, payload_manifest_sha256=manifest_hash,
               payload_manifest_bytes=len(body), installed_size_kb=(installed_bytes + 1023) // 1024,
               filename=f"{row['package']}_{version}_{row['architecture']}.deb")
    row['relative_path'] = row['pack'] + '/' + row['filename']
    sources._validate_python_plan_extension(row, row['package'])
    return body


def verify_tree(tree, row):
    expected = {member['path']: member for member in row['members']}
    require(len(expected) == len(row['members']), 'duplicate measured payload member')
    found = set()
    for directory, dirs, files in os.walk(tree, followlinks=False):
        if Path(directory) == tree:
            require('DEBIAN' in dirs, 'missing package control directory')
            dirs.remove('DEBIAN')
        for name in dirs + files:
            path = Path(directory) / name
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            rel = path.relative_to(tree).as_posix()
            require(rel in expected, 'unmeasured package payload member: ' + rel)
            item = expected[rel]
            require(stat.S_IMODE(info.st_mode) == item['mode'], 'package member mode differs: ' + rel)
            if item['kind'] == 'symlink':
                require(stat.S_ISLNK(info.st_mode) and os.readlink(path) == item['target'],
                        'package symlink differs: ' + rel)
            else:
                require(item['kind'] == 'regular' and stat.S_ISREG(info.st_mode) and
                        info.st_size == item['size'] and digest(path) == item['sha256'],
                        'package member differs: ' + rel)
            found.add(rel)
    require(found == set(expected), 'package is missing measured payload members')


def verify_binary_needs(tree, row):
    """Recheck DT_NEEDED for every binary bound to a replaced provider."""
    binaries = {}
    for binding in row['python_payload']['native_bindings']:
        if any(binding['provided_by'].startswith('debian:' + name + '=') for name in NEW):
            binaries.setdefault(binding['binary'], set()).add(binding['soname'])
    members = {item['path']: item for item in row['members']}
    for rel, expected in binaries.items():
        require(rel in members and members[rel]['kind'] == 'regular', 'unmeasured native binary: ' + rel)
        text = run(['readelf', '--wide', '--dynamic', tree / rel], output=True)
        needed = set(re.findall(r'\(NEEDED\).*?\[(.*?)\]', text))
        require(expected <= needed, 'native binary dependencies differ from measured bindings: ' + rel)
    return len(binaries)


def replace_control(tree, old, row):
    control = tree / 'DEBIAN/control'
    require({p.name for p in control.parent.iterdir()} == {'control'}, 'unexpected maintainer script or control member')
    raw = control.read_text(encoding='utf-8')
    for field, previous, updated in (('Package', old['package'], row['package']),
                                    ('Architecture', old['architecture'], row['architecture']),
                                    ('Version', old['version'], row['version']),
                                    ('Installed-Size', str(old['installed_size_kb']), str(row['installed_size_kb'])),
                                    ('Depends', ', '.join(old['dependency_pins']), ', '.join(row['dependency_pins']))):
        pattern = r'^' + re.escape(field) + r': (.*)$'
        found = re.findall(pattern, raw, flags=re.M)
        require(found == [previous], 'original control field differs: ' + field)
        raw = re.sub(pattern, lambda _m: field + ': ' + updated, raw, count=1, flags=re.M)
    control.write_text(raw, encoding='utf-8', newline='\n')


def normalize_times(tree):
    for directory, dirs, files in os.walk(tree, topdown=False, followlinks=False):
        for name in dirs + files:
            os.utime(Path(directory) / name, (EPOCH, EPOCH), follow_symlinks=False)
        os.utime(directory, (EPOCH, EPOCH), follow_symlinks=False)


def rebuild_package(old_cache, row, output, work):
    original = copy.deepcopy(row)
    archive = checked_file(old_cache / original['relative_path'], original['sha256'], original['bytes'])
    tree = work / original['package']
    tree.mkdir()
    run(['dpkg-deb', '-R', archive, tree])
    verify_tree(tree, original)
    verify_binary_needs(tree, original)
    body = rebind_record(row)
    path = tree / row['payload_manifest_path']
    path.write_bytes(body)
    replace_control(tree, original, row)
    verify_tree(tree, row)
    normalize_times(tree)
    dest = output / row['relative_path']
    dest.parent.mkdir(parents=True, exist_ok=True)
    run(['dpkg-deb', '--root-owner-group', '--threads-max=1', '-Zgzip', '-z9', '--build', tree, dest])
    require(control_fields(dest) == {'Package': row['package'], 'Version': row['version'],
                                     'Architecture': row['architecture']}, 'rebuilt package identity differs')
    row['bytes'] = dest.stat().st_size
    row['sha256'] = digest(dest)


def index_bytes(rows, output):
    blocks = []
    for row in rows:
        path = output / row['relative_path']
        fields = [('Package', row['package']), ('Version', row['version']), ('Architecture', row['architecture']),
                  ('Maintainer', row['maintainer']), ('Installed-Size', row['installed_size_kb']),
                  ('Depends', ', '.join(row['dependency_pins'])), ('Priority', row['priority']),
                  ('Section', row['section']), ('Filename', row['relative_path']), ('Size', row['bytes']),
                  ('MD5sum', digest(path, 'md5')), ('SHA1', digest(path, 'sha1')),
                  ('SHA256', row['sha256']), ('SHA512', digest(path, 'sha512'))]
        block = ''.join(f'{key}: {value}\n' for key, value in fields)
        block += (f"Description: {row['app_id']} ({row['version']}) - {row['description']}\n"
                  ' Herizon-managed package repacked from the measured RC3 payload and RC4 provider pins\n'
                  f" (python-plan; SHA-256 {row['python_plan_sha256']}).\n License: {row['license']['spdx']}.\n")
        blocks.append(block)
    return ('\n'.join(blocks) + '\n').encode('utf-8')


def gzip_bytes(body):
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode='wb', filename='', mtime=0, compresslevel=9) as stream:
        stream.write(body)
    return out.getvalue()


def release_bytes(indexes):
    lines = ['Origin: Herizon', 'Label: Herizon App Packs', 'Suite: trixie-herizon',
             'Codename: herizon', 'Date: ' + DATE, 'Architectures: amd64', 'Components: development']
    for label, algorithm in [('MD5Sum', 'md5'), ('SHA1', 'sha1'), ('SHA256', 'sha256'), ('SHA512', 'sha512')]:
        lines.append(label + ':')
        for name, body in sorted(indexes.items()):
            lines.append(f' {hashlib.new(algorithm, body).hexdigest()} {len(body)} {name}')
    return ('\n'.join(lines) + '\n').encode('utf-8')


def finish_metadata(manifest, output, native_evidence):
    rows = manifest['packages']
    index = index_bytes(rows, output)
    indexes = {'development/binary-amd64/Packages': index,
               'development/binary-amd64/Packages.gz': gzip_bytes(index)}
    dist = output / 'dists/trixie-herizon'
    for rel, body in indexes.items():
        path = dist / rel; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(body)
    release = release_bytes(indexes)
    (dist / 'Release').write_bytes(release)
    repository = manifest['repository']
    repository['release_date_utc'] = DATE
    repository['release_unsigned'] = True
    repository['indices'] = [{'path': 'dists/trixie-herizon/' + rel, 'bytes': len(body),
                              'sha256': hashlib.sha256(body).hexdigest()}
                             for rel, body in sorted(indexes.items())]
    repository['release'] = {'path': 'dists/trixie-herizon/Release', 'bytes': len(release),
                             **{alg: hashlib.new(alg, release).hexdigest()
                                for alg in ('md5', 'sha1', 'sha256', 'sha512')}}
    repository['pins'] = [{key: row[key] for key in ('architecture', 'bytes', 'depends', 'filename',
                           'pack', 'package', 'relative_path', 'sha256', 'version')} for row in rows]
    sources._match_repository_pins(repository, {row['package']: row for row in rows})
    (output / 'app-pack-extensions.json').write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n', encoding='utf-8', newline='\n')
    (output / 'app-pack-extensions-versions.tsv').write_text('pack\tpackage\tversion\n' +
        ''.join(f"{row['pack']}\t{row['package']}\t{row['version']}\n" for row in rows), encoding='utf-8', newline='\n')
    artifacts = {row['package']: {'architecture': row['architecture'], 'bytes': row['bytes'],
                                  'sha256': row['sha256']} for row in rows}
    (output / 'artifact-manifest.json').write_text(json.dumps(artifacts, indent=2, sort_keys=True) + '\n', encoding='utf-8', newline='\n')
    report = {'state': 'unsigned; not installable until signed and verified',
              'payload': 'original application files preserved; metadata and exact provider pins changed',
              'native_symbol_counts': native_evidence, 'guest_runtime_verified': False,
              'provider_inputs': NEW, 'original_manifest_sha256': OLD_MANIFEST_SHA256}
    (output / 'rc4-extension-build-report.json').write_text(json.dumps(report, indent=2, sort_keys=True) + '\n', encoding='utf-8', newline='\n')


def build(input_dir, lock_path, output):
    root, lock_path = Path(input_dir).resolve(strict=True), Path(lock_path).resolve(strict=True)
    dest = Path(output).resolve()
    require(not dest.exists() and root not in dest.parents and dest not in root.parents,
            'output must be a new directory separate from inputs')
    old_cache = root / 'old'
    raw = checked_file(old_cache / 'app-pack-extensions.json', OLD_MANIFEST_SHA256).read_bytes()
    checked_file(old_cache / 'app-pack-extensions-versions.tsv', OLD_VERSIONS_SHA256)
    manifest = json.loads(raw)
    require(tuple(row['package'] for row in manifest['packages']) == PACKAGES, 'unexpected package set or ordering')
    for row in manifest['packages']:
        sources._validate_python_plan_extension(row, row['package'])
        checked_file(old_cache / row['relative_path'], row['sha256'], row['bytes'])
    old, files, replacements = provider_inputs(root, lock_path, manifest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.rc4-extensions-', dir=dest.parent) as temp:
        work = Path(temp) / 'work'; work.mkdir()
        candidate = Path(temp) / 'candidate'; candidate.mkdir()
        evidence = verify_native_providers(manifest, files, replacements, work)
        for row in manifest['packages']:
            rebuild_package(old_cache, row, candidate, work)
        finish_metadata(manifest, candidate, evidence)
        require(not dest.exists(), 'output was created concurrently')
        os.rename(candidate, dest)
    return dest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', required=True, type=Path)
    parser.add_argument('--lock', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    print('Unsigned RC4 candidate:', build(args.inputs, args.lock, args.output))


if __name__ == '__main__':
    main()
