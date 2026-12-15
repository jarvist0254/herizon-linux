import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


SOURCE_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = SOURCE_ROOT / "os_image" / "prepare_app_packs.sh"


@pytest.fixture
def app_pack_build_fixture(tmp_path):
    if os.name != 'posix':
        pytest.skip('requires a POSIX filesystem and shell; run this integration test under Linux')
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("requires bash for isolated build-helper integration test")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "id").write_text("#!/bin/sh\necho 0\n", encoding="utf-8")
    (bin_dir / "id").chmod(0o755)
    (bin_dir / "apt-cache").write_text(
        """#!/usr/bin/python3
import json, os, pathlib, sys
args = sys.argv[1:]
if os.environ.get('REQUIRE_EMPTY_STATE') == '1':
    status = pathlib.Path(next(a.split('=', 1)[1] for a in args if a.startswith('Dir::State::status=')))
    extended = pathlib.Path(next(a.split('=', 1)[1] for a in args if a.startswith('Dir::State::extended_states=')))
    assert status.is_file() and status.stat().st_size == 0
    assert extended.is_file() and extended.stat().st_size == 0
print('pkg: ' + args[-1] + '\\n  Candidate: ' + os.environ.get('CANDIDATE_VERSION', '1.0-1'))
""",
        encoding="utf-8",
    )
    (bin_dir / "apt-cache").chmod(0o755)
    apt_get = bin_dir / "apt-get"
    apt_get.write_text(
        """#!/usr/bin/python3
import json, os, pathlib, sys
args = sys.argv[1:]
if 'update' in args:
    raise SystemExit(0)
status = pathlib.Path(next(a.split('=', 1)[1] for a in args if a.startswith('Dir::State::status=')))
assert status.is_file() and status.stat().st_size == 0
packages = args[args.index('install') + 1:]
closures = {'alpha-pkg': ['alpha-pkg_1.0-1_amd64.deb', 'shared-lib_1.0-1_amd64.deb'],
            'beta-pkg': ['beta-pkg_1.0-1_amd64.deb', 'shared-lib_1.0-1_amd64.deb']}
expected = sorted({name for pkg in packages for name in closures[pkg]})
row_mode = os.environ.get('URI_ROW_MODE', '')
if row_mode == 'three_field_epoch':
    expected = [name.replace('_1.0-1_', '_1%3a1.0-1_') for name in expected]
if '--print-uris' in args:
    planned_archives = pathlib.Path(next(a.split('=', 1)[1].rstrip('/') for a in args if a.startswith('Dir::Cache::archives=')))
    assert planned_archives.is_dir() and not any(planned_archives.iterdir())
    default_archives = pathlib.Path(os.environ['FAKE_DEFAULT_ARCHIVES'])
    if row_mode == 'two_fields':
        print("'https://example.invalid/a.deb' a-pkg_1.0-1_amd64.deb")
    elif row_mode == 'five_fields':
        print("'https://example.invalid/a.deb' a-pkg_1.0-1_amd64.deb 123 deadbeef extra")
    elif row_mode == 'bad_size':
        print("'https://example.invalid/a.deb' a-pkg_1.0-1_amd64.deb 0 deadbeef")
    elif row_mode == 'three_field_epoch':
        for name in expected:
            print("'https://example.invalid/" + name + "' " + name + " 123456")
    elif row_mode == 'unsafe_filename':
        print("'https://example.invalid/a.deb' ../unsafe.deb 123 deadbeef")
    elif os.environ.get('BAD_URIS') == '1':
        print("'https://example.invalid/a.deb' ../unsafe.deb 1 SHA256:deadbeef")
    else:
        for name in expected:
            if not any(a.startswith('Dir::Cache::archives=') for a in args) and (default_archives / name).exists():
                continue
            print("'https://example.invalid/" + name + "' " + name + " 1 SHA256:deadbeef")
elif '--download-only' in args:
    archives = pathlib.Path(next(a.split('=', 1)[1].rstrip('/') for a in args if a.startswith('Dir::Cache::archives=')))
    archives.mkdir(parents=True, exist_ok=True)
    for name in expected:
        if os.environ.get('MISSING_ARCHIVE') == name:
            continue
        path = archives / name
        if not path.exists():
            package, version, architecture = name[:-4].rsplit('_', 2)
            version = version.replace('1%3a', '1:')
            path.write_text(json.dumps({'Package': package, 'Version': version,
                                        'Architecture': architecture}))
else:
    raise SystemExit(9)
""",
        encoding="utf-8",
    )
    apt_get.chmod(0o755)
    dpkg_deb = bin_dir / "dpkg-deb"
    dpkg_deb.write_text(
        """#!/usr/bin/python3
import json, os, pathlib, sys
assert sys.argv[1] == '--field'
metadata = json.loads(pathlib.Path(sys.argv[2]).read_text())
if os.environ.get('WRONG_ARCHIVE_VERSION') == metadata['Package']:
    metadata['Version'] = '9.9-1'
print('\\n'.join(f'{key}: {value}' for key, value in metadata.items()))
""",
        encoding="utf-8",
    )
    dpkg_deb.chmod(0o755)
    dpkg = bin_dir / "dpkg"
    dpkg.write_text("#!/bin/sh\necho amd64\n", encoding="utf-8")
    dpkg.chmod(0o755)
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({
        "selection_count": 3,
        "entries": [{"name": "core-pkg", "pack": "core", "core": True},
                    {"name": "alpha-pkg", "pack": "alpha", "core": False},
                    {"name": "beta-pkg", "pack": "beta", "core": False}],
        "packs": {"core": "Core", "alpha": "Alpha", "beta": "Beta"},
    }), encoding="utf-8")
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    default_archives = tmp_path / "default-apt-cache"
    default_archives.mkdir()
    (default_archives / "shared-lib_1.0-1_amd64.deb").write_text("already cached", encoding="utf-8")
    env = os.environ.copy()
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["HERIZON_APP_PACKS_IMAGE_BUILD"] = "1"
    env["FAKE_DEFAULT_ARCHIVES"] = str(default_archives)
    return bash, catalog, cache_root, env


def test_pack_cache_contains_only_its_dependency_closure_and_shares_archive_bytes(app_pack_build_fixture):
    bash, catalog, cache_root, env = app_pack_build_fixture
    manifest = cache_root / 'app-pack-versions.tsv'
    manifest.write_text('previous manifest\n', encoding='utf-8')
    previous_manifest_inode = manifest.stat().st_ino
    result = subprocess.run(
        [bash, str(SCRIPT), str(catalog), str(cache_root)], env=env,
        text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    alpha = cache_root / "alpha"
    beta = cache_root / "beta"
    assert {p.name for p in alpha.glob("*.deb")} == {
        "alpha-pkg_1.0-1_amd64.deb", "shared-lib_1.0-1_amd64.deb"
    }
    assert {p.name for p in beta.glob("*.deb")} == {
        "beta-pkg_1.0-1_amd64.deb", "shared-lib_1.0-1_amd64.deb"
    }
    assert (alpha / "shared-lib_1.0-1_amd64.deb").samefile(
        beta / "shared-lib_1.0-1_amd64.deb")
    assert "shared hardlink closure" in result.stdout
    assert manifest.stat().st_ino != previous_manifest_inode
    assert manifest.read_text(encoding='utf-8').startswith('pack\tpackage\tversion\n')
    assert not list(cache_root.glob('.app-pack-versions.*'))


def test_malformed_apt_archive_filename_fails_before_pack_caches_are_written(app_pack_build_fixture):
    bash, catalog, cache_root, env = app_pack_build_fixture
    env["BAD_URIS"] = "1"
    result = subprocess.run(
        [bash, str(SCRIPT), str(catalog), str(cache_root)], env=env,
        text=True, capture_output=True, check=False,
    )
    assert result.returncode != 0
    assert "unsafe archive filename" in result.stderr
    assert not (cache_root / "alpha").exists()
    assert not (cache_root / "beta").exists()


def test_three_field_security_repo_rows_and_epoch_escaped_archive_names_are_accepted(app_pack_build_fixture):
    bash, catalog, cache_root, env = app_pack_build_fixture
    env['URI_ROW_MODE'] = 'three_field_epoch'
    env['CANDIDATE_VERSION'] = '1:1.0-1'
    result = subprocess.run(
        [bash, str(SCRIPT), str(catalog), str(cache_root)], env=env,
        text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (cache_root / 'alpha' / 'alpha-pkg_1%3a1.0-1_amd64.deb').is_file()
    assert (cache_root / 'beta' / 'beta-pkg_1%3a1.0-1_amd64.deb').is_file()
    assert 'alpha-pkg\t1:1.0-1' in (cache_root / 'app-pack-versions.tsv').read_text()


@pytest.mark.parametrize(('row_mode', 'expected_error'), [
    ('two_fields', 'malformed archive URI row'),
    ('five_fields', 'malformed archive URI row'),
    ('bad_size', 'malformed archive URI row'),
    ('unsafe_filename', 'unsafe archive filename'),
])
def test_malformed_apt_print_uri_rows_fail_before_pack_caches_are_written(app_pack_build_fixture, row_mode, expected_error):
    bash, catalog, cache_root, env = app_pack_build_fixture
    env['URI_ROW_MODE'] = row_mode
    result = subprocess.run(
        [bash, str(SCRIPT), str(catalog), str(cache_root)], env=env,
        text=True, capture_output=True, check=False,
    )
    assert result.returncode != 0
    assert expected_error in result.stderr
    assert not (cache_root / 'alpha').exists()
    assert not (cache_root / 'beta').exists()


def test_incomplete_later_pack_download_preserves_all_existing_pack_caches(app_pack_build_fixture):
    bash, catalog, cache_root, env = app_pack_build_fixture
    env["MISSING_ARCHIVE"] = "beta-pkg_1.0-1_amd64.deb"
    (cache_root / "alpha").mkdir()
    (cache_root / "beta").mkdir()
    alpha_old = cache_root / "alpha" / "previous-alpha.deb"
    beta_old = cache_root / "beta" / "previous-beta.deb"
    alpha_old.write_text("keep alpha until every closure validates", encoding="utf-8")
    beta_old.write_text("keep beta until every closure validates", encoding="utf-8")
    result = subprocess.run(
        [bash, str(SCRIPT), str(catalog), str(cache_root)], env=env,
        text=True, capture_output=True, check=False,
    )
    assert result.returncode != 0
    assert "APT archive closure incomplete for beta" in result.stderr
    assert alpha_old.read_text(encoding="utf-8") == "keep alpha until every closure validates"
    assert beta_old.read_text(encoding="utf-8") == "keep beta until every closure validates"


def test_pack_traversal_is_rejected_without_touching_outside_sentinel(app_pack_build_fixture, tmp_path):
    bash, catalog, cache_root, env = app_pack_build_fixture
    data = json.loads(catalog.read_text())
    data['entries'][1]['pack'] = '../outside'
    data['packs'] = {'core': 'Core', '../outside': 'Unsafe', 'beta': 'Beta'}
    catalog.write_text(json.dumps(data), encoding='utf-8')
    outside = cache_root.parent / 'outside'
    outside.mkdir()
    sentinel = outside / 'keep.deb'
    sentinel.write_text('preserve outside data', encoding='utf-8')
    result = subprocess.run(
        [bash, str(SCRIPT), str(catalog), str(cache_root)], env=env,
        text=True, capture_output=True, check=False,
    )
    assert result.returncode != 0
    assert sentinel.read_text(encoding='utf-8') == 'preserve outside data'


def test_symlink_cache_root_with_trailing_separator_is_rejected(app_pack_build_fixture, tmp_path):
    bash, catalog, cache_root, env = app_pack_build_fixture
    external = tmp_path / 'external-cache-root'
    external.mkdir()
    sentinel = external / 'preserve.txt'
    sentinel.write_text('preserve external cache', encoding='utf-8')
    linked_root = cache_root.parent / 'cache-link'
    linked_root.symlink_to(external, target_is_directory=True)
    result = subprocess.run(
        [bash, str(SCRIPT), str(catalog), str(linked_root) + '/'], env=env,
        text=True, capture_output=True, check=False,
    )
    assert result.returncode != 0
    assert sentinel.read_text(encoding='utf-8') == 'preserve external cache'
    assert not (external / 'alpha').exists()


def test_entry_cannot_reference_pack_missing_from_catalog(app_pack_build_fixture):
    bash, catalog, cache_root, env = app_pack_build_fixture
    data = json.loads(catalog.read_text())
    data['selection_count'] += 1
    data['entries'].append({'name': 'orphan-pkg', 'pack': 'orphan', 'core': False})
    catalog.write_text(json.dumps(data), encoding='utf-8')
    result = subprocess.run(
        [bash, str(SCRIPT), str(catalog), str(cache_root)], env=env,
        text=True, capture_output=True, check=False,
    )
    assert result.returncode != 0
    assert 'unknown pack assignment' in result.stderr
    assert not (cache_root / 'alpha').exists()


def test_later_pack_symlink_is_rejected_before_any_existing_cache_is_removed(app_pack_build_fixture, tmp_path):
    bash, catalog, cache_root, env = app_pack_build_fixture
    alpha = cache_root / 'alpha'
    alpha.mkdir()
    old_alpha = alpha / 'previous-alpha.deb'
    old_alpha.write_text('preserve alpha cache', encoding='utf-8')
    external = tmp_path / 'external-pack-cache'
    external.mkdir()
    sentinel = external / 'keep.deb'
    sentinel.write_text('preserve external cache', encoding='utf-8')
    (cache_root / 'beta').symlink_to(external, target_is_directory=True)
    result = subprocess.run(
        [bash, str(SCRIPT), str(catalog), str(cache_root)], env=env,
        text=True, capture_output=True, check=False,
    )
    assert result.returncode != 0
    assert old_alpha.read_text(encoding='utf-8') == 'preserve alpha cache'
    assert sentinel.read_text(encoding='utf-8') == 'preserve external cache'


@pytest.mark.parametrize('link_kind', ['symlink', 'hardlink'])
def test_manifest_link_is_rejected_without_changing_external_sentinel(app_pack_build_fixture, tmp_path, link_kind):
    bash, catalog, cache_root, env = app_pack_build_fixture
    sentinel = tmp_path / 'external-manifest.tsv'
    sentinel.write_text('external manifest stays intact', encoding='utf-8')
    manifest = cache_root / 'app-pack-versions.tsv'
    if link_kind == 'symlink':
        manifest.symlink_to(sentinel)
    else:
        os.link(sentinel, manifest)
    result = subprocess.run(
        [bash, str(SCRIPT), str(catalog), str(cache_root)], env=env,
        text=True, capture_output=True, check=False,
    )
    assert result.returncode != 0
    assert sentinel.read_text(encoding='utf-8') == 'external manifest stays intact'


@pytest.mark.parametrize('candidate,wrong_archive', [('2.0-1', ''), ('1.0-1', 'alpha-pkg')])
def test_direct_archive_metadata_must_match_empty_state_candidate(app_pack_build_fixture, candidate, wrong_archive):
    bash, catalog, cache_root, env = app_pack_build_fixture
    env['CANDIDATE_VERSION'] = candidate
    if wrong_archive:
        env['WRONG_ARCHIVE_VERSION'] = wrong_archive
    result = subprocess.run(
        [bash, str(SCRIPT), str(catalog), str(cache_root)], env=env,
        text=True, capture_output=True, check=False,
    )
    assert result.returncode != 0
    assert 'does not match APT candidate' in result.stderr
    assert not (cache_root / 'app-pack-versions.tsv').exists()


def test_candidate_policy_uses_the_same_empty_dpkg_state_as_archive_resolution(app_pack_build_fixture):
    bash, catalog, cache_root, env = app_pack_build_fixture
    env['REQUIRE_EMPTY_STATE'] = '1'
    result = subprocess.run(
        [bash, str(SCRIPT), str(catalog), str(cache_root)], env=env,
        text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
