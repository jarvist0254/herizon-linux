import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


PRODUCT = Path(__file__).resolve().parents[1]
MODULE_PATH = PRODUCT / "os_image" / "installed" / "validate_build_inputs.py"
spec = importlib.util.spec_from_file_location("validate_build_inputs", MODULE_PATH)
module = importlib.util.module_from_spec(spec) if spec and MODULE_PATH.exists() else None
if module is not None and spec and spec.loader:
    spec.loader.exec_module(module)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validator():
    fn = getattr(module, "validate_build_inputs", None)
    assert callable(fn), "the fail-closed build input validator must be implemented"
    return fn


BUILD_MAP = {
    "build_iso.sh": "os_image/build_iso.sh",
    "boot_acceptance.py": "os_image/boot_acceptance.py",
    "isolinux.cfg": "os_image/isolinux.cfg",
    "grub.cfg": "os_image/grub.cfg",
    "grub-early.cfg": "os_image/grub-early.cfg",
    "herizon-archive-keyring.asc": "builder-context/herizon-archive-keyring.asc",
    "herizon-logo.svg": "builder-context/herizon-logo.svg",
    "herizon-wallpaper-official.png": "builder-context/herizon-wallpaper-official.png",
}


def fixture(tmp_path):
    source = tmp_path / "source"
    build = tmp_path / "build"
    source.mkdir()
    build.mkdir()
    source_files = {}
    dockerfile = b"ARG BASE_IMAGE=qualified-local-builder\n"
    dockerfile_path = source / "os_image" / "Dockerfile"
    dockerfile_path.parent.mkdir(parents=True, exist_ok=True)
    dockerfile_path.write_bytes(dockerfile)
    source_files["os_image/Dockerfile"] = dockerfile
    for filename, relative in BUILD_MAP.items():
        if filename == "herizon-archive-keyring.asc":
            content = (b"-----BEGIN PGP PUBLIC KEY BLOCK-----\npublic fixture\n"
                       b"-----END PGP PUBLIC KEY BLOCK-----\n")
        else:
            content = ("fixture:" + relative + "\n").encode()
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        source_files[relative] = content
        (build / filename).write_bytes(content)
    manifest = {
        "schema": "herizon-source-v1",
        "release_version": "1.2.0",
        "files": [
            {"path": path, "bytes": len(data), "sha256": sha(data)}
            for path, data in sorted(source_files.items())
        ],
    }
    manifest_bytes = (json.dumps(manifest, indent=2) + "\n").encode()
    (source / "source-inputs.json").write_bytes(manifest_bytes)
    return source, build, sha(manifest_bytes)


def run(source, build, pin, version="1.2.0", package_version="1.2.0"):
    return validator()(source, build, version, package_version, pin)


def test_literal_capture_shaped_inputs_are_verified_without_mutation(tmp_path):
    source, build, pin = fixture(tmp_path)
    before = sorted((p.relative_to(tmp_path).as_posix(), p.read_bytes())
                    for p in tmp_path.rglob("*") if p.is_file())
    result = run(source, build, pin)
    after = sorted((p.relative_to(tmp_path).as_posix(), p.read_bytes())
                   for p in tmp_path.rglob("*") if p.is_file())
    assert result["status"] == "BUILD_INPUTS_VERIFIED"
    assert result["release_version"] == "1.2.0"
    assert result["source_manifest_sha256"] == pin
    assert result["build_files_checked"] == len(BUILD_MAP)
    assert result["commands_executed"] == []
    assert before == after


@pytest.mark.parametrize("version,package_version", [("1.1.0", "1.2.0"), ("1.2.0", "1.1.0")])
def test_release_and_package_versions_must_match_capture(tmp_path, version, package_version):
    source, build, pin = fixture(tmp_path)
    with pytest.raises(ValueError, match="version"):
        run(source, build, pin, version, package_version)


def test_same_size_build_asset_tamper_is_rejected(tmp_path):
    source, build, pin = fixture(tmp_path)
    target = build / "grub.cfg"
    target.write_bytes(target.read_bytes().replace(b"fixture", b"tamper!"))
    with pytest.raises(ValueError, match="mismatch"):
        run(source, build, pin)


def test_missing_build_input_is_rejected(tmp_path):
    source, build, pin = fixture(tmp_path)
    (build / "herizon-logo.svg").unlink()
    with pytest.raises(ValueError, match="missing|inventory"):
        run(source, build, pin)


def test_unlisted_build_file_is_rejected(tmp_path):
    source, build, pin = fixture(tmp_path)
    (build / "old-wallpaper.png").write_bytes(b"stale")
    with pytest.raises(ValueError, match="extra|inventory"):
        run(source, build, pin)


def test_unlisted_source_file_is_rejected(tmp_path):
    source, build, pin = fixture(tmp_path)
    (source / "os_image" / "debug.log").write_text("unlisted")
    with pytest.raises(ValueError, match="extra|inventory"):
        run(source, build, pin)


def test_source_manifest_pin_and_source_bytes_are_enforced(tmp_path):
    source, build, pin = fixture(tmp_path)
    (source / "os_image" / "build_iso.sh").write_bytes(b"changed source bytes!\n")
    with pytest.raises(ValueError, match="mismatch"):
        run(source, build, pin)
    with pytest.raises(ValueError, match="manifest.*SHA|pin"):
        run(source, build, "0" * 64)


def test_private_archive_key_is_rejected(tmp_path):
    source, build, pin = fixture(tmp_path)
    key = build / "herizon-archive-keyring.asc"
    private = b"-----BEGIN PGP PRIVATE KEY BLOCK-----\nsecret\n"
    key.write_bytes(private)
    source_key = source / "builder-context" / "herizon-archive-keyring.asc"
    source_key.write_bytes(private)
    manifest_path = source / "source-inputs.json"
    manifest = json.loads(manifest_path.read_text())
    row = next(row for row in manifest["files"]
               if row["path"] == "builder-context/herizon-archive-keyring.asc")
    row["bytes"], row["sha256"] = len(private), sha(private)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    pin = sha(manifest_path.read_bytes())
    with pytest.raises(ValueError, match="public key"):
        run(source, build, pin)


def test_public_key_bundle_with_embedded_private_armor_is_rejected(tmp_path):
    source, build, pin = fixture(tmp_path)
    key = (build / "herizon-archive-keyring.asc")
    original = key.read_bytes()
    mixed = original + b"-----BEGIN RSA PRIVATE KEY-----\nsecret\n"
    key.write_bytes(mixed)
    source_key = source / "builder-context" / "herizon-archive-keyring.asc"
    source_key.write_bytes(mixed)
    manifest_path = source / "source-inputs.json"
    manifest = json.loads(manifest_path.read_text())
    row = next(row for row in manifest["files"]
               if row["path"] == "builder-context/herizon-archive-keyring.asc")
    row["bytes"], row["sha256"] = len(mixed), sha(mixed)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    with pytest.raises(ValueError, match="public key"):
        run(source, build, sha(manifest_path.read_bytes()))


def test_source_manifest_rejects_duplicate_or_unsafe_paths(tmp_path):
    source, build, pin = fixture(tmp_path)
    manifest_path = source / "source-inputs.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["files"].append(dict(manifest["files"][0]))
    manifest_path.write_text(json.dumps(manifest) + "\n")
    duplicate_pin = sha(manifest_path.read_bytes())
    with pytest.raises(ValueError, match="duplicate|path"):
        run(source, build, duplicate_pin)


def test_source_manifest_rejects_unsafe_path(tmp_path):
    source, build, pin = fixture(tmp_path)
    manifest_path = source / "source-inputs.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["files"][0]["path"] = "../outside"
    manifest_path.write_text(json.dumps(manifest) + "\n")
    with pytest.raises(ValueError, match="unsafe|canonical"):
        run(source, build, sha(manifest_path.read_bytes()))


def test_symlinked_build_asset_is_rejected(tmp_path):
    source, build, pin = fixture(tmp_path)
    target = build / "isolinux.cfg"
    saved = target.read_bytes()
    target.unlink()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_bytes(saved)
    try:
        target.symlink_to(elsewhere)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")
    with pytest.raises(ValueError, match="symlink|regular"):
        run(source, build, pin)
