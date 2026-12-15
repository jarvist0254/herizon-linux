import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile

import pytest

PRODUCT = Path(__file__).resolve().parents[1]
SUT = PRODUCT / "os_image" / "installed" / "install_frozen_app_pack_cache.py"
SPEC = importlib.util.spec_from_file_location("install_frozen_app_pack_cache", SUT)
cache_installer = importlib.util.module_from_spec(SPEC) if SPEC and SUT.exists() else None
if SPEC and SUT.exists():
    SPEC.loader.exec_module(cache_installer)

PACKS = [
    "accessibility", "creative", "development", "games", "internet",
    "media", "office", "science", "system", "cybersecurity",
]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def fixture(root):
    input_root = root / "captured-input"
    input_root.mkdir()
    packs = {"core": "Core"} | {pack: pack for pack in PACKS}
    entries = []
    for index, pack in enumerate(PACKS):
        entries.append({"name": f"pkg-{index}", "pack": pack, "core": False})
    catalog = {
        "schema_version": 1,
        "suite": "Debian 13 trixie",
        "architecture": "amd64",
        "selection_count": len(entries),
        "packs": packs,
        "entries": entries,
    }
    catalog_path = root / "catalog.json"
    catalog_bytes = (json.dumps(catalog, sort_keys=True, indent=2) + "\n").encode()
    put(catalog_path, catalog_bytes)

    inrelease = b"Fixture root-verified InRelease bytes\n"
    inrelease_path = put(input_root / "apt" / "InRelease", inrelease)
    deb_rows = []
    identity_rows = []
    versions = ["pack\tpackage\tversion\n"]
    package_stanzas = []
    for index, pack in enumerate(PACKS):
        package = f"pkg-{index}"
        version = "1.0-1"
        architecture = "amd64"
        deb = f"synthetic Debian archive bytes for {package}\n".encode()
        relative = f"{pack}/{package}_{version}_{architecture}.deb"
        put(input_root / relative, deb)
        deb_sha = sha(deb)
        deb_rows.append({"path": relative, "bytes": len(deb), "sha256": deb_sha})
        identity_rows.append({
            "pack": pack,
            "package": package,
            "version": version,
            "architecture": architecture,
            "path": relative,
            "sha256": deb_sha,
            "packages_metadata_sha256": "pending",
        })
        versions.append(f"{pack}\t{package}\t{version}\n")
        package_stanzas.append(
            f"Package: {package}\nVersion: {version}\nArchitecture: {architecture}\n"
            f"SHA256: {deb_sha}\nSize: {len(deb)}\nFilename: pool/{relative}\n"
        )
    packages_bytes = ("\n".join(package_stanzas) + "\n").encode()
    packages_path = put(input_root / "apt" / "Packages", packages_bytes)
    packages_sha = sha(packages_bytes)
    for row in identity_rows:
        row["packages_metadata_sha256"] = packages_sha
    versions_bytes = "".join(versions).encode()
    put(input_root / "app-pack-versions.tsv", versions_bytes)
    declared = deb_rows + [{
        "path": "app-pack-versions.tsv",
        "bytes": len(versions_bytes),
        "sha256": sha(versions_bytes),
    }]
    metadata = [
        {"path": "apt/InRelease", "role": "InRelease", "bytes": len(inrelease), "sha256": sha(inrelease)},
        {"path": "apt/Packages", "role": "Packages", "bytes": len(packages_bytes), "sha256": packages_sha},
    ]
    manifest = {
        "schema": "herizon-frozen-app-pack-cache-v1",
        "catalog_sha256": sha(catalog_bytes),
        "pack_ids": PACKS,
        "signed_closure_evidence": {
            "status": "VERIFIED_SIGNED_APT_CLOSURE",
            "metadata": metadata,
            "direct_packages": identity_rows,
        },
        "files": declared,
    }
    manifest_bytes = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    put(input_root / "manifest.json", manifest_bytes)
    output = root / "out-parent" / "frozen-app-cache"
    return {
        "input": input_root,
        "catalog": catalog_path,
        "output": output,
        "manifest": manifest,
        "manifest_sha": sha(manifest_bytes),
        "packages": PACKS,
    }


def require_sut():
    assert cache_installer is not None, "install_frozen_app_pack_cache.py is not implemented yet"
    return cache_installer


def test_installer_copies_only_validated_frozen_cache_files_atomically(tmp_path):
    data = fixture(tmp_path)
    result = require_sut().install_frozen_app_pack_cache(
        data["input"], data["output"], data["manifest_sha"], data["catalog"]
    )
    expected = {row["path"] for row in data["manifest"]["files"]}
    actual = {path.relative_to(data["output"]).as_posix() for path in data["output"].rglob("*") if path.is_file()}
    assert actual == expected
    assert result["status"] == "FROZEN_CACHE_HASHES_VERIFIED_COPIED"
    assert result["file_count"] == len(expected)
    assert not (data["output"] / "apt").exists()
    assert not (data["output"] / "manifest.json").exists()
    for row in data["manifest"]["files"]:
        copied = data["output"] / row["path"]
        assert copied.stat().st_size == row["bytes"]
        assert sha(copied.read_bytes()) == row["sha256"]
        if os.name == "posix":
            assert copied.stat().st_mode & 0o777 == 0o644


def test_installer_requires_manifest_digest_before_creating_destination_parent(tmp_path):
    data = fixture(tmp_path)
    with pytest.raises(require_sut().FrozenCacheInstallError, match="manifest SHA-256 mismatch"):
        require_sut().install_frozen_app_pack_cache(data["input"], data["output"], "0" * 64, data["catalog"])
    assert not data["output"].parent.exists()


def test_installer_requires_catalog_hash_to_match_captured_catalog(tmp_path):
    data = fixture(tmp_path)
    data["manifest"]["catalog_sha256"] = "0" * 64
    manifest_bytes = (json.dumps(data["manifest"], sort_keys=True, indent=2) + "\n").encode()
    put(data["input"] / "manifest.json", manifest_bytes)
    with pytest.raises(require_sut().FrozenCacheInstallError, match="catalog SHA-256 mismatch"):
        require_sut().install_frozen_app_pack_cache(data["input"], data["output"], sha(manifest_bytes), data["catalog"])
    assert not data["output"].parent.exists()


def test_installer_rejects_same_size_tampered_archive_bytes(tmp_path):
    data = fixture(tmp_path)
    row = next(x for x in data["manifest"]["files"] if x["path"].endswith(".deb"))
    path = data["input"] / row["path"]
    path.write_bytes(b"X" * row["bytes"])
    with pytest.raises(require_sut().FrozenCacheInstallError, match="file SHA-256 mismatch"):
        require_sut().install_frozen_app_pack_cache(data["input"], data["output"], data["manifest_sha"], data["catalog"])
    assert not data["output"].parent.exists()


def test_installer_rejects_symlinked_archive_without_writing_output(tmp_path):
    data = fixture(tmp_path)
    target = tmp_path / "external.deb"
    target.write_bytes(b"external archive sentinel")
    row = next(x for x in data["manifest"]["files"] if x["path"].endswith(".deb"))
    source = data["input"] / row["path"]
    source.unlink()
    try:
        source.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"filesystem does not permit symlink fixture: {exc}")
    with pytest.raises(require_sut().FrozenCacheInstallError, match="symlink"):
        require_sut().install_frozen_app_pack_cache(data["input"], data["output"], data["manifest_sha"], data["catalog"])
    assert target.read_bytes() == b"external archive sentinel"
    assert not data["output"].parent.exists()


def test_installer_rejects_manifest_path_traversal_and_duplicate_paths(tmp_path):
    for change, message in (
        (lambda m: m["files"].__setitem__(0, {**m["files"][0], "path": "../escape.deb"}), "unsafe relative path"),
        (lambda m: m["files"].append(dict(m["files"][0])), "duplicate manifest file path"),
    ):
        case = tmp_path / f"case-{message.replace(' ', '-')}-{len(list(tmp_path.iterdir()))}"
        case.mkdir()
        data = fixture(case)
        change(data["manifest"])
        raw = (json.dumps(data["manifest"], sort_keys=True, indent=2) + "\n").encode()
        put(data["input"] / "manifest.json", raw)
        with pytest.raises(require_sut().FrozenCacheInstallError, match=message):
            require_sut().install_frozen_app_pack_cache(data["input"], data["output"], sha(raw), data["catalog"])
        assert not data["output"].parent.exists()


def test_installer_rejects_missing_or_extra_archive_in_pack_directory(tmp_path):
    data = fixture(tmp_path)
    row = next(x for x in data["manifest"]["files"] if x["path"].startswith("office/"))
    (data["input"] / row["path"]).unlink()
    with pytest.raises(require_sut().FrozenCacheInstallError, match="declared cache file is missing"):
        require_sut().install_frozen_app_pack_cache(data["input"], data["output"], data["manifest_sha"], data["catalog"])
    assert not data["output"].parent.exists()


def test_installer_rejects_unlisted_extra_archive_in_pack_directory(tmp_path):
    data = fixture(tmp_path)
    put(data["input"] / "office" / "unlisted_1.0-1_amd64.deb", b"unlisted")
    with pytest.raises(require_sut().FrozenCacheInstallError, match="missing or extra pack archive"):
        require_sut().install_frozen_app_pack_cache(data["input"], data["output"], data["manifest_sha"], data["catalog"])
    assert not data["output"].parent.exists()


def test_installer_reconciles_versions_with_catalog_and_signed_packages_metadata(tmp_path):
    data = fixture(tmp_path)
    direct = data["manifest"]["signed_closure_evidence"]["direct_packages"][0]
    direct["version"] = "9.9-1"
    raw = (json.dumps(data["manifest"], sort_keys=True, indent=2) + "\n").encode()
    put(data["input"] / "manifest.json", raw)
    with pytest.raises(require_sut().FrozenCacheInstallError, match="version selection disagrees with APT Packages evidence"):
        require_sut().install_frozen_app_pack_cache(data["input"], data["output"], sha(raw), data["catalog"])
    assert not data["output"].parent.exists()


def test_installer_rejects_app_pack_versions_rows_not_matching_catalog(tmp_path):
    data = fixture(tmp_path)
    versions = data["input"] / "app-pack-versions.tsv"
    changed = versions.read_text().replace("office\tpkg-6\t1.0-1", "office	unknown-pkg	1.0-1")
    versions.write_bytes(changed.encode("utf-8"))
    row = next(x for x in data["manifest"]["files"] if x["path"] == "app-pack-versions.tsv")
    payload = versions.read_bytes()
    row.update({"bytes": len(payload), "sha256": sha(payload)})
    raw = (json.dumps(data["manifest"], sort_keys=True, indent=2) + "\n").encode()
    put(data["input"] / "manifest.json", raw)
    with pytest.raises(require_sut().FrozenCacheInstallError, match="version rows differ from catalog"):
        require_sut().install_frozen_app_pack_cache(data["input"], data["output"], sha(raw), data["catalog"])
    assert not data["output"].parent.exists()


def test_installer_hashes_signed_metadata_and_requires_index_binding(tmp_path):
    data = fixture(tmp_path)
    packages = data["input"] / "apt" / "Packages"
    packages.write_bytes(packages.read_bytes().replace(b"pkg-0", b"pkg-9", 1))
    with pytest.raises(require_sut().FrozenCacheInstallError, match="signed metadata SHA-256 mismatch"):
        require_sut().install_frozen_app_pack_cache(data["input"], data["output"], data["manifest_sha"], data["catalog"])
    assert not data["output"].parent.exists()


def test_installer_rejects_direct_package_with_unbound_packages_index_hash(tmp_path):
    data = fixture(tmp_path)
    data["manifest"]["signed_closure_evidence"]["direct_packages"][0]["packages_metadata_sha256"] = "0" * 64
    raw = (json.dumps(data["manifest"], sort_keys=True, indent=2) + "\n").encode()
    put(data["input"] / "manifest.json", raw)
    with pytest.raises(require_sut().FrozenCacheInstallError, match="does not reference bound Packages metadata"):
        require_sut().install_frozen_app_pack_cache(data["input"], data["output"], sha(raw), data["catalog"])
    assert not data["output"].parent.exists()


@pytest.mark.parametrize("field,value", [("architecture", ["amd64"]), ("path", "not-a-pack-deb-path")])
def test_installer_rejects_malformed_direct_identity_without_uncaught_exception(tmp_path, field, value):
    data = fixture(tmp_path)
    data["manifest"]["signed_closure_evidence"]["direct_packages"][0][field] = value
    raw = (json.dumps(data["manifest"], sort_keys=True, indent=2) + "\n").encode()
    put(data["input"] / "manifest.json", raw)
    with pytest.raises(require_sut().FrozenCacheInstallError):
        require_sut().install_frozen_app_pack_cache(data["input"], data["output"], sha(raw), data["catalog"])
    assert not data["output"].parent.exists()


def test_installer_refuses_existing_output_without_changing_it(tmp_path):
    data = fixture(tmp_path)
    data["output"].mkdir(parents=True)
    sentinel = put(data["output"] / "keep", b"keep")
    with pytest.raises(require_sut().FrozenCacheInstallError, match="output directory must be new"):
        require_sut().install_frozen_app_pack_cache(data["input"], data["output"], data["manifest_sha"], data["catalog"])
    assert sentinel.read_bytes() == b"keep"


def test_installer_rejects_output_nested_in_input_root(tmp_path):
    data = fixture(tmp_path)
    data["output"] = data["input"] / "installed-cache"
    with pytest.raises(require_sut().FrozenCacheInstallError, match="input and output roots overlap"):
        require_sut().install_frozen_app_pack_cache(data["input"], data["output"], data["manifest_sha"], data["catalog"])
    assert not data["output"].exists()


def test_cli_requires_image_build_guard(tmp_path):
    data = fixture(tmp_path)
    env = os.environ.copy()
    env.pop("HERIZON_IMAGE_BUILD", None)
    command = [
        sys.executable, str(SUT), "--input-root", str(data["input"]),
        "--output", str(data["output"]), "--manifest-sha256", data["manifest_sha"],
        "--catalog", str(data["catalog"]),
    ]
    run = __import__("subprocess").run(command, env=env, capture_output=True, text=True)
    assert run.returncode != 0
    assert "HERIZON_IMAGE_BUILD=1" in run.stderr
    assert not data["output"].exists()
