"""Tests for the planned app-pack version readback contract in qualify_installed.py.

The SUT (os_image/installed/qualify_installed.py) is being modified by another
writer AFTER this file is finished; these tests target the planned contract,
not today's code.  The new probe API (parse_versions_tsv, parse_dpkg_identity,
app_pack_version_readback, and constants CORE_EXPECTED, FROZEN_VERSIONS_FILE,
FROZEN_MANIFEST_PIN_SOURCE, CORE_BASELINE_NAME, CORE_BASELINE_SHA256,
DPKG_QUERY_ARGV) does not exist yet, so the readback/parser tests are expected
to be RED until the probe writer lands the implementation.

=== Windows constraint ===
qualify_installed.py imports `pwd` at module top level, which does not exist on
Windows.  The SUT is loaded with a pwd stub below; os.getuid-based helpers
(host_snapshot, _current_identity, default_assistance_state) are never invoked.

=== Contract decisions pinned by these tests (documented ambiguities) ===
* TSV acquisition short-circuits the readback: if the frozen TSV is absent,
  non-UTF-8, CRLF, or missing the trailing LF, the probe reports NOT_CHECKED
  WITHOUT running the dpkg query, with an empty rows list and
  hash_binding["row_count"] == 0.  (The parent brief allowed either
  "row_count == 0" or "rows all NOT_CHECKED"; row_count == 0 was chosen.)
* The `row_count` metric lives in hash_binding (evidence dict spec).
* dpkg-query exit != 0 / timed_out / oversize output => every row NOT_CHECKED,
  overall NOT_CHECKED (per the required-test list; the contract's "FAIL if the
  query failed with no output" clause is not applied to avoid contradicting
  test 19).
* parse_dpkg_identity rows are keyed {"version", "architecture", "status"}
  and binary names are returned plain (":arch" suffix stripped).
* The evidence field for the human-readable note is "detail".
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

PRODUCT_ROOT = Path(__file__).resolve().parents[1]
REAL_CATALOG_PATH = PRODUCT_ROOT / "os_image" / "app_catalog.json"
SUT_PATH = PRODUCT_ROOT / "os_image" / "installed" / "qualify_installed.py"

# --- planned-new-contract constants (asserted against, not imported) ---------
EXPECTED_DPKG_QUERY_ARGV = [
    "/usr/bin/dpkg-query", "-W",
    "-f=${binary:Package}\t${Version}\t${Architecture}\t${db:Status-Abbrev}\n",
]
MAX_DPKG_OUTPUT_CHARS = 4_194_304
CORE_BASELINE_NAME = "base-installed-package-identities-001.tsv"
CORE_BASELINE_SHA256 = "c1d3482f8fe4a3533fe832e4d102584fb7cfdae8e3bd0120efe631bed28a456b"

# 30 core package pins from output/core-pin-derivation.json (pristine builder
# baseline base-installed-package-identities-001.tsv), embedded verbatim.
CORE_PINS: dict[str, dict[str, str]] = {
    "atril": {"version": "1.26.2-4+deb13u1", "architecture": "amd64"},
    "dbus-x11": {"version": "1.16.2-2", "architecture": "amd64"},
    "evince": {"version": "48.1-3+deb13u1", "architecture": "amd64"},
    "file-roller": {"version": "44.5-1", "architecture": "amd64"},
    "firefox-esr": {"version": "153.4.0esr-1~deb13u1", "architecture": "amd64"},
    "fonts-dejavu-core": {"version": "2.37-8", "architecture": "all"},
    "fonts-liberation2": {"version": "1:2.1.5-3", "architecture": "all"},
    "gnome-keyring": {"version": "48.0-1", "architecture": "amd64"},
    "gvfs": {"version": "1.57.2-2+deb13u1", "architecture": "amd64"},
    "gvfs-backends": {"version": "1.57.2-2+deb13u1", "architecture": "amd64"},
    "gvfs-fuse": {"version": "1.57.2-2+deb13u1", "architecture": "amd64"},
    "mate-polkit": {"version": "1.26.1-4+b1", "architecture": "amd64"},
    "mousepad": {"version": "0.6.3-1", "architecture": "amd64"},
    "network-manager-gnome": {"version": "1.36.0-3+b1", "architecture": "amd64"},
    "pavucontrol": {"version": "6.1-1", "architecture": "amd64"},
    "ristretto": {"version": "0.13.3-1", "architecture": "amd64"},
    "thunar": {"version": "4.20.2-1+deb13u1", "architecture": "amd64"},
    "xfce4-appfinder": {"version": "4.20.0-2", "architecture": "amd64"},
    "xfce4-notifyd": {"version": "0.9.7-2", "architecture": "amd64"},
    "xfce4-panel": {"version": "4.20.4-1", "architecture": "amd64"},
    "xfce4-power-manager": {"version": "4.20.0-1", "architecture": "amd64"},
    "xfce4-screenshooter": {"version": "1.11.1-1", "architecture": "amd64"},
    "xfce4-session": {"version": "4.20.2-2", "architecture": "amd64"},
    "xfce4-settings": {"version": "4.20.1-1", "architecture": "amd64"},
    "xfce4-taskmanager": {"version": "1.5.8-1", "architecture": "amd64"},
    "xfce4-terminal": {"version": "1.1.4-1", "architecture": "amd64"},
    "xfdesktop4": {"version": "4.20.1-1", "architecture": "amd64"},
    "xfwm4": {"version": "4.20.0-1", "architecture": "amd64"},
    "xinit": {"version": "1.4.2-1", "architecture": "amd64"},
    "xorg": {"version": "1:7.7+24+deb13u1", "architecture": "amd64"},
}

REQUIRED_ROW_KEYS = {"name", "pack", "core", "expected", "installed", "architecture", "match"}


# --- SUT loading with the pwd stub (pwd does not exist on Windows) ------------
def _load_sut() -> Any:
    try:
        import pwd  # Use the real POSIX module on Linux; avoid global pollution.
    except ImportError:
        fake_pwd = types.ModuleType("pwd")
        fake_pwd.getpwuid = lambda uid: types.SimpleNamespace(pw_name="herizon")
        sys.modules["pwd"] = fake_pwd
    spec = importlib.util.spec_from_file_location("qualify_installed", str(SUT_PATH))
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


q = _load_sut()


# --- catalog + fixture-data helpers -------------------------------------------
def make_catalog() -> dict[str, Any]:
    """Load the REAL catalog structure from os_image/app_catalog.json."""
    data = json.loads(REAL_CATALOG_PATH.read_text(encoding="utf-8"))
    assert data["selection_count"] == 226
    assert len(data["entries"]) == 226
    core_count = sum(bool(entry.get("core")) for entry in data["entries"])
    assert core_count == 30
    assert 226 - core_count == 196
    return data


def optional_keys(catalog: dict[str, Any]) -> set[tuple[str, str]]:
    return {(entry["pack"], entry["name"]) for entry in catalog["entries"] if not entry.get("core")}


def first_optional_name(catalog: dict[str, Any]) -> str:
    return next(entry["name"] for entry in catalog["entries"] if not entry.get("core"))


def build_tsv(catalog: dict[str, Any], *, versions: dict[tuple[str, str], str] | None = None,
              header: str = "pack\tpackage\tversion", drop: set[tuple[str, str]] | None = None) -> str:
    """Build the frozen TSV for a tmp cache root from the real catalog's optional entries."""
    rows = []
    for entry in catalog["entries"]:
        if entry.get("core"):
            continue
        key = (entry["pack"], entry["name"])
        if drop and key in drop:
            continue
        version = versions.get(key, "1.0-1") if versions else "1.0-1"
        rows.append(f"{entry['pack']}\t{entry['name']}\t{version}")
    return "\n".join([header, *rows]) + "\n"


def build_dpkg_stdout(catalog: dict[str, Any], tsv_versions: dict[tuple[str, str], str], *,
                      omitted: set[str] | None = None,
                      version_overrides: dict[str, str] | None = None,
                      arch_overrides: dict[str, str] | None = None) -> str:
    """Fake dpkg-query 4-column stdout: every catalog package installed at the expected version."""
    lines = []
    for entry in catalog["entries"]:
        name = entry["name"]
        if omitted and name in omitted:
            continue
        if entry.get("core"):
            version = CORE_PINS[name]["version"]
            architecture = CORE_PINS[name]["architecture"]
        else:
            version = tsv_versions[(entry["pack"], name)]
            architecture = q.FROZEN_OPTIONAL_EXPECTED[(entry["pack"], name)]["architecture"]
        if version_overrides:
            version = version_overrides.get(name, version)
        if arch_overrides:
            architecture = arch_overrides.get(name, architecture)
        lines.append(f"{name}\t{version}\t{architecture}\tii ")
    return "\n".join(lines) + "\n"


class FakeRunner:
    """Drop-in for q.command: records argv/timeout and returns canned evidence."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.exit_code = 0
        self.stdout = ""
        self.stderr = ""
        self.timed_out = False

    def __call__(self, argv: list[str], *, timeout: int = 90, env: dict[str, Any] | None = None) -> dict[str, Any]:
        self.calls.append({"argv": list(argv), "timeout": timeout})
        return {
            "argv": list(argv), "exit_code": self.exit_code, "stdout": self.stdout,
            "stderr": self.stderr, "duration_seconds": 0.1, "timed_out": self.timed_out,
        }


@pytest.fixture
def readback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """Global fixture: stubs q.command with a fake for EVERY readback test, and
    pins the module constants to tmp files so no real subprocess can run."""
    catalog = make_catalog()
    monkeypatch.setattr(q, "CORE_EXPECTED", dict(CORE_PINS))
    monkeypatch.setattr(q, "CATALOG", REAL_CATALOG_PATH)
    monkeypatch.setattr(q, "FROZEN_VERSIONS_FILE", tmp_path / "app-pack-versions.tsv")
    monkeypatch.setattr(q, "FROZEN_MANIFEST_PIN_SOURCE", tmp_path / "source-inputs.json")
    monkeypatch.setattr(q, "FROZEN_CATALOG_SHA256", hashlib.sha256(REAL_CATALOG_PATH.read_bytes()).hexdigest())
    monkeypatch.setattr(q, "FROZEN_VERSIONS_SHA256", hashlib.sha256(build_tsv(make_catalog()).encode("utf-8")).hexdigest())
    monkeypatch.setattr(q, "FROZEN_MANIFEST_SHA256", "ab" * 32)
    frozen_manifest = json.loads(SIGNED_MANIFEST_PATH.read_text(encoding="utf-8"))
    signed_architectures = {
        (row["pack"], row["package"]): row["architecture"]
        for row in frozen_manifest["signed_closure_evidence"]["direct_packages"]
    }
    monkeypatch.setattr(q, "FROZEN_OPTIONAL_EXPECTED", {
        (entry["pack"], entry["name"]): {
            "version": "1.0-1",
            "architecture": signed_architectures[(entry["pack"], entry["name"])],
        }
        for entry in catalog["entries"] if not entry.get("core")
    })
    runner = FakeRunner()
    monkeypatch.setattr(q, "command", runner)

    tsv_text = build_tsv(catalog)
    tsv_path = tmp_path / "app-pack-versions.tsv"
    tsv_path.write_bytes(tsv_text.encode("utf-8"))  # write_bytes: no Windows CRLF translation

    manifest_sha256 = "ab" * 32
    manifest_path = tmp_path / "source-inputs.json"
    manifest_path.write_bytes(
        json.dumps({"frozen_app_pack_cache": {"manifest_sha256": manifest_sha256}}).encode("utf-8")
    )

    def invoke() -> dict[str, Any]:
        return q.app_pack_version_readback(
            catalog, versions_path=tsv_path, manifest_pin_source=manifest_path, runner=runner,
        )

    return SimpleNamespace(
        catalog=catalog,
        tsv_versions={key: "1.0-1" for key in optional_keys(catalog)},
        tsv_text=tsv_text, tsv_path=tsv_path,
        manifest_path=manifest_path, manifest_sha256=manifest_sha256,
        runner=runner, invoke=invoke,
    )


def row_by_name(result: dict[str, Any], name: str) -> dict[str, Any]:
    return next(row for row in result["rows"] if row["name"] == name)


# --- 1. parse_versions_tsv ----------------------------------------------------
def test_parse_versions_tsv_accepts_full_real_catalog_table():
    """196-row table built from the real catalog parses to exactly the optional keys."""
    catalog = make_catalog()
    expected_keys = optional_keys(catalog)
    assert len(expected_keys) == 196
    text = build_tsv(catalog, versions={key: "1.0-1" for key in expected_keys})
    parsed = q.parse_versions_tsv(text, expected_keys)
    assert set(parsed) == expected_keys
    assert all(version == "1.0-1" for version in parsed.values())


def test_parse_versions_tsv_rejects_wrong_header():
    catalog = make_catalog()
    keys = optional_keys(catalog)
    for bad_header in ("pack\tpackage\tVersion", "pack package version", "pack\tpackage"):
        with pytest.raises(ValueError):
            q.parse_versions_tsv(build_tsv(catalog, header=bad_header), keys)


@pytest.mark.parametrize("mangled", [
    "office\tlibreoffice-writer",            # 2 fields
    "office\tlibreoffice-writer\t1.0-1\tx",  # 4 fields
])
def test_parse_versions_tsv_rejects_wrong_field_count(mangled):
    """Replace one valid row with a 2- or 4-field row: the malformed-row check
    fires during the per-line loop regardless of the final key-set equality."""
    catalog = make_catalog()
    keys = optional_keys(catalog)
    lines = build_tsv(catalog).splitlines()
    assert len(mangled.split("\t")) != 3
    text = "\n".join([lines[0], mangled, *lines[2:]]) + "\n"
    with pytest.raises(ValueError):
        q.parse_versions_tsv(text, keys)


def test_parse_versions_tsv_rejects_duplicate_row():
    catalog = make_catalog()
    keys = optional_keys(catalog)
    first = sorted(keys)[0]
    dup_row = f"{first[0]}\t{first[1]}\t9.9.9-9"
    lines = build_tsv(catalog).splitlines()
    text = "\n".join([lines[0], dup_row, *lines[1:]]) + "\n"
    with pytest.raises(ValueError, match="duplicate"):
        q.parse_versions_tsv(text, keys)


def test_parse_versions_tsv_rejects_missing_row():
    catalog = make_catalog()
    keys = optional_keys(catalog)
    missing = sorted(keys)[0]
    text = build_tsv(catalog, drop={missing})
    assert text.count("1.0-1") == 195
    with pytest.raises(ValueError, match="differ from catalog"):
        q.parse_versions_tsv(text, keys)


def test_parse_versions_tsv_rejects_extra_row():
    catalog = make_catalog()
    keys = optional_keys(catalog)
    pack = sorted(keys)[0][0]
    extra_row = f"{pack}\tpackage-not-in-catalog\t1.0-1"
    lines = build_tsv(catalog).splitlines()
    text = "\n".join([lines[0], *lines[1:], extra_row]) + "\n"
    with pytest.raises(ValueError, match="differ from catalog"):
        q.parse_versions_tsv(text, keys)


@pytest.mark.parametrize("unknown_pack", ["core", "boguspack"])
def test_parse_versions_tsv_rejects_unknown_pack(unknown_pack):
    catalog = make_catalog()
    keys = optional_keys(catalog)
    row = f"{unknown_pack}\tsome-package\t1.0-1"
    lines = build_tsv(catalog).splitlines()
    text = "\n".join([lines[0], *lines[1:], row]) + "\n"
    with pytest.raises(ValueError, match="unknown pack"):
        q.parse_versions_tsv(text, keys)


def test_parse_versions_tsv_rejects_invalid_version_token():
    catalog = make_catalog()
    keys = optional_keys(catalog)
    pack = sorted(keys)[0][0]
    lines = build_tsv(catalog).splitlines()
    text = "\n".join([lines[0], f"{pack}\tvalid-name-here\t1.0 1", *lines[1:]]) + "\n"
    with pytest.raises(ValueError):
        q.parse_versions_tsv(text, keys)


def test_parse_versions_tsv_rejects_invalid_package_token():
    catalog = make_catalog()
    keys = optional_keys(catalog)
    pack = sorted(keys)[0][0]
    lines = build_tsv(catalog).splitlines()
    text = "\n".join([lines[0], f"{pack}\tNotAPackageName\t1.0-1", *lines[1:]]) + "\n"
    with pytest.raises(ValueError):
        q.parse_versions_tsv(text, keys)


def test_parse_versions_tsv_accepts_epoch_versions():
    catalog = make_catalog()
    keys = optional_keys(catalog)
    two_keys = sorted(keys)[:2]
    versions = {key: "1.0-1" for key in keys}
    versions[two_keys[0]] = "4:25.2.3-2+deb13u8"
    versions[two_keys[1]] = "1:2.5.0-11"
    text = build_tsv(catalog, versions=versions)
    parsed = q.parse_versions_tsv(text, keys)
    assert parsed[two_keys[0]] == "4:25.2.3-2+deb13u8"
    assert parsed[two_keys[1]] == "1:2.5.0-11"


# --- 2. parse_dpkg_identity ----------------------------------------------------
def test_parse_dpkg_identity_parses_valid_four_column_lines():
    text = (
        "firefox-esr\t153.4.0esr-1~deb13u1\tamd64\tii \n"
        "fonts-dejavu-core\t2.37-8\tall\tii \n"
        "libreoffice-writer\t4:25.2.3-2+deb13u8\tamd64\tii \n"
    )
    parsed = q.parse_dpkg_identity(text)
    assert parsed == {
        "firefox-esr": {"version": "153.4.0esr-1~deb13u1", "architecture": "amd64", "status": "ii "},
        "fonts-dejavu-core": {"version": "2.37-8", "architecture": "all", "status": "ii "},
        "libreoffice-writer": {"version": "4:25.2.3-2+deb13u8", "architecture": "amd64", "status": "ii "},
    }
    # typed fields are strings and status[:2] is what callers consume
    for identity in parsed.values():
        assert isinstance(identity["version"], str)
        assert isinstance(identity["architecture"], str)
        assert isinstance(identity["status"], str)
        assert identity["status"][:2] == "ii"


def test_parse_dpkg_identity_skips_blank_lines():
    text = "mousepad\t0.6.3-1\tamd64\tii \n\n   \nthunar\t4.20.2-1+deb13u1\tamd64\tii \n"
    parsed = q.parse_dpkg_identity(text)
    assert set(parsed) == {"mousepad", "thunar"}


@pytest.mark.parametrize("bad_line", [
    "gimp\t3.0.4-3+deb13u11",            # 3 fields
    "inkscape\t1.4-6\tamd64\tii \textra",  # 5 fields
    "no-tabs-here",                        # 1 field
])
def test_parse_dpkg_identity_rejects_malformed_lines(bad_line):
    with pytest.raises(ValueError, match="malformed dpkg identity line"):
        q.parse_dpkg_identity("firefox-esr\t153.4.0esr-1~deb13u1\tamd64\tii \n" + bad_line + "\n")


def test_parse_dpkg_identity_strips_architecture_suffix():
    parsed = q.parse_dpkg_identity("libfoo:amd64\t1.0-1\tamd64\tii \n")
    assert "libfoo" in parsed
    assert "libfoo:amd64" not in parsed


# --- 3. app_pack_version_readback --------------------------------------------
def test_readback_happy_path_all_match_pass(readback):
    readback.runner.stdout = build_dpkg_stdout(readback.catalog, readback.tsv_versions)
    result = readback.invoke()

    assert result["status"] == "PASS"
    assert isinstance(result["detail"], str) and result["detail"]

    rows = result["rows"]
    assert len(rows) == 226
    assert [row["name"] for row in rows] == [entry["name"] for entry in readback.catalog["entries"]]
    assert all(row["match"] == "MATCH" for row in rows)
    for row in rows:
        assert REQUIRED_ROW_KEYS <= set(row.keys())
        entry = next(e for e in readback.catalog["entries"] if e["name"] == row["name"])
        assert row["pack"] == entry["pack"] and row["core"] == bool(entry["core"])
        if entry["core"]:
            assert row["expected"] == CORE_PINS[entry["name"]]["version"]
            assert row["architecture"] == CORE_PINS[entry["name"]]["architecture"]
        else:
            assert row["expected"] == "1.0-1"

    binding = result["hash_binding"]
    assert binding["catalog_sha256"] == hashlib.sha256(REAL_CATALOG_PATH.read_bytes()).hexdigest()
    assert binding["tsv_sha256"] == hashlib.sha256(readback.tsv_path.read_bytes()).hexdigest()
    assert binding["manifest_sha256"] == readback.manifest_sha256
    assert binding["core_baseline_sha256"] == CORE_BASELINE_SHA256
    assert binding["core_baseline_count"] == 30
    assert binding["pinned_core_count"] == 30
    assert binding["row_count"] == 226
    assert all(binding[key] for key in
               ("catalog_sha256", "tsv_sha256", "manifest_sha256", "core_baseline_sha256"))

    assert len(readback.runner.calls) == 1
    assert readback.runner.calls[0]["timeout"] == 120


def test_readback_version_mismatch_rows_fail(readback):
    optional = first_optional_name(readback.catalog)
    readback.runner.stdout = build_dpkg_stdout(
        readback.catalog, readback.tsv_versions,
        version_overrides={optional: "9.9.9-1", "atril": "9.9.9-1"},
    )
    result = readback.invoke()

    assert result["status"] == "FAIL"
    assert row_by_name(result, optional)["match"] == "MISMATCH"
    assert row_by_name(result, "atril")["match"] == "MISMATCH"
    assert row_by_name(result, optional)["expected"] == "1.0-1"
    assert row_by_name(result, optional)["installed"] == "9.9.9-1"
    assert row_by_name(result, "atril")["expected"] == CORE_PINS["atril"]["version"]

    def _is_mismatch(row):
        return row["name"] in {optional, "atril"} and row["match"] == "MISMATCH"
    assert sum(1 for row in result["rows"] if _is_mismatch(row)) == 2


def test_readback_missing_package_row_not_checked(readback):
    """Query exit 0 but one catalog package has no dpkg line: that row is
    NOT_CHECKED (absence is never inferred as installed nor as mismatch)."""
    optional = first_optional_name(readback.catalog)
    readback.runner.stdout = build_dpkg_stdout(
        readback.catalog, readback.tsv_versions, omitted={optional},
    )
    result = readback.invoke()

    missing_row = row_by_name(result, optional)
    assert missing_row["match"] == "NOT_CHECKED"
    assert missing_row["installed"] is None
    assert missing_row["expected"] == "1.0-1"
    assert result["status"] == "NOT_CHECKED"
    # every other row still matched
    matched = [row for row in result["rows"] if row["name"] != optional]
    assert all(row["match"] == "MATCH" for row in matched)


def test_readback_core_wrong_architecture_is_mismatch(readback):
    readback.runner.stdout = build_dpkg_stdout(
        readback.catalog, readback.tsv_versions, arch_overrides={"atril": "all"},
    )
    result = readback.invoke()

    assert row_by_name(result, "atril")["match"] == "MISMATCH"
    assert row_by_name(result, "atril")["architecture"] == "all"
    assert result["status"] == "FAIL"


def test_readback_dpkg_query_failure_not_checked(readback):
    readback.runner.exit_code = 1
    readback.runner.stdout = ""  # query produced no output
    result = readback.invoke()

    assert result["status"] == "NOT_CHECKED"
    assert len(result["rows"]) == 226
    assert all(row["match"] == "NOT_CHECKED" for row in result["rows"])
    assert result["hash_binding"]["row_count"] == 226


def test_readback_dpkg_timeout_not_checked(readback):
    readback.runner.timed_out = True
    readback.runner.stdout = build_dpkg_stdout(readback.catalog, readback.tsv_versions)
    result = readback.invoke()

    assert result["status"] == "NOT_CHECKED"
    assert all(row["match"] == "NOT_CHECKED" for row in result["rows"])


def test_readback_oversize_output_not_checked(readback):
    readback.runner.stdout = "x" * (MAX_DPKG_OUTPUT_CHARS + 1)
    result = readback.invoke()

    assert result["status"] == "NOT_CHECKED"
    assert all(row["match"] == "NOT_CHECKED" for row in result["rows"])
    assert len(readback.runner.calls) == 1


def test_readback_tsv_missing_short_circuits(readback):
    """Absent TSV -> NOT_CHECKED before any dpkg query; no rows are built and
    the sole command runner is never invoked (documented short-circuit)."""
    readback.tsv_path.unlink()
    result = readback.invoke()

    assert result["status"] == "NOT_CHECKED"
    assert "app-pack-versions.tsv" in result["detail"]
    assert result["hash_binding"]["row_count"] == 0
    assert result["rows"] == []
    assert readback.runner.calls == []


def test_readback_tsv_drift_not_checked(readback):
    """One row removed from the TSV -> key set differs from catalog -> NOT_CHECKED."""
    missing = sorted(readback.tsv_versions)[0]
    drifted = build_tsv(readback.catalog, drop={missing})
    assert drifted.count("1.0-1") == 195
    readback.tsv_path.write_bytes(drifted.encode("utf-8"))

    result = readback.invoke()

    assert result["status"] == "NOT_CHECKED"
    assert "differ from catalog" in result["detail"]
    assert readback.runner.calls == []


def test_readback_manifest_pin_source_missing_not_checked(readback):
    readback.manifest_path.unlink()
    result = readback.invoke()

    assert result["status"] != "PASS"
    assert result["status"] == "NOT_CHECKED"
    assert result["hash_binding"]["manifest_sha256"] is None


@pytest.mark.parametrize("malformed", [b"{not valid json", b'{"frozen_app_pack_cache": {}}'])
def test_readback_manifest_pin_source_malformed_not_checked(readback, malformed):
    readback.manifest_path.write_bytes(malformed)
    result = readback.invoke()

    assert result["status"] == "NOT_CHECKED"
    assert result["hash_binding"]["manifest_sha256"] is None


def test_readback_unpinned_core_row_count_not_226(readback, monkeypatch):
    """One core name missing from CORE_EXPECTED: row_count is 195+30=225, never 226."""
    reduced = dict(CORE_PINS)
    del reduced["atril"]
    monkeypatch.setattr(q, "CORE_EXPECTED", reduced)
    readback.runner.stdout = build_dpkg_stdout(readback.catalog, readback.tsv_versions)

    result = readback.invoke()

    binding = result["hash_binding"]
    assert binding["row_count"] != 226
    assert binding["row_count"] == 195 + len(CORE_PINS)  # 225 per the contract formula
    assert binding["pinned_core_count"] == 29
    assert binding["core_baseline_count"] == 30
    assert result["status"] == "NOT_CHECKED"
    assert row_by_name(result, "atril")["match"] == "NOT_CHECKED"
    assert row_by_name(result, "atril")["expected"] is None


def test_readback_full_pins_full_tsv_reports_226(readback):
    """226 total is reported only when all 30 core pins AND all 196 TSV rows are present."""
    readback.runner.stdout = build_dpkg_stdout(readback.catalog, readback.tsv_versions)
    result = readback.invoke()
    assert result["hash_binding"]["row_count"] == 226
    assert len(result["rows"]) == 226


def test_readback_uses_read_only_dpkg_query_argv(readback):
    """The only subprocess argv ever built is the read-only dpkg-query sentinel:
    no apt-get/apt/dpkg install/update/sudo/pkexec argv is constructed."""
    readback.runner.stdout = build_dpkg_stdout(readback.catalog, readback.tsv_versions)
    result = readback.invoke()
    assert result["status"] == "PASS"

    assert len(readback.runner.calls) == 1
    call = readback.runner.calls[0]
    argv = call["argv"]
    assert argv == EXPECTED_DPKG_QUERY_ARGV
    assert call["timeout"] == 120
    assert argv[0] == "/usr/bin/dpkg-query"
    assert argv[0].endswith("dpkg-query")
    for token in argv:
        assert "install" not in token.lower()
        assert "update" not in token.lower()
        assert "apt" not in token.lower()
        assert "sudo" not in token.lower()
        assert "pkexec" not in token.lower()


@pytest.mark.parametrize("violation", ["crlf", "no_trailing_newline", "non_utf8"])
def test_readback_tsv_encoding_violations_not_checked(readback, violation):
    if violation == "crlf":
        payload = readback.tsv_text.replace("\n", "\r\n").encode("utf-8")
    elif violation == "no_trailing_newline":
        payload = readback.tsv_text[:-1].encode("utf-8")
    else:
        payload = b"pack\tpackage\tversion\n\xff\n"
    readback.tsv_path.write_bytes(payload)

    result = readback.invoke()

    assert result["status"] == "NOT_CHECKED"
    assert "app-pack-versions.tsv" in result["detail"]
    assert readback.runner.calls == []


# --- fixture integrity --------------------------------------------------------
def test_core_pins_cover_real_catalog_core_selection():
    """The embedded CORE_PINS literal must exactly match the catalog's 30 core names."""
    catalog = make_catalog()
    core_names = {entry["name"] for entry in catalog["entries"] if entry.get("core")}
    assert len(core_names) == 30
    assert set(CORE_PINS) == core_names
    assert len(CORE_PINS) == 30
    assert CORE_BASELINE_SHA256 == "c1d3482f8fe4a3533fe832e4d102584fb7cfdae8e3bd0120efe631bed28a456b"

# --- private repair proposal regression tests ---------------------------------
REPAIR_ROOT = Path(__file__).resolve().parent / "fixtures" / "installed-version-readback"
SIGNED_MANIFEST_PATH = REPAIR_ROOT / "actual-frozen-cache-manifest-002.json"
SIGNED_TSV_PATH = REPAIR_ROOT / "app-pack-versions.tsv"
ACCEPTED_CATALOG_SHA256 = "5f6b75637b7cb19a638faeea3b4e71d03138790d7c0a168752c84d386d86aebb"
ACCEPTED_TSV_SHA256 = "e6117a1406fa0744542f6c1f594525cb400684e7914891148ccbb305027e2b54"
ACCEPTED_MANIFEST_SHA256 = "8e9802859c7c5ffdf4b276d271958d0347a58d17d718485f4a96f662c8ae1208"


def _signed_inputs(tmp_path: Path):
    q.CATALOG = REAL_CATALOG_PATH
    manifest_bytes = SIGNED_MANIFEST_PATH.read_bytes()
    manifest = json.loads(manifest_bytes)
    direct = {(row["pack"], row["package"]): row for row in manifest["signed_closure_evidence"]["direct_packages"]}
    tsv_bytes = SIGNED_TSV_PATH.read_bytes()
    versions = q.parse_versions_tsv(tsv_bytes.decode("utf-8"), optional_keys(make_catalog()))
    source_inputs = tmp_path / "source-inputs.json"
    source_inputs.write_text(json.dumps({"frozen_app_pack_cache": {
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest()
    }}), encoding="utf-8")
    return manifest, direct, versions, source_inputs


def _signed_dpkg_stdout(catalog, direct, versions, *, arch_overrides=None, omit=None):
    lines = []
    for entry in catalog["entries"]:
        name = entry["name"]
        if omit and name in omit:
            continue
        if entry.get("core"):
            version = CORE_PINS[name]["version"]
            architecture = CORE_PINS[name]["architecture"]
        else:
            signed = direct[(entry["pack"], name)]
            version = versions[(entry["pack"], name)]
            architecture = signed["architecture"]
        if arch_overrides and name in arch_overrides:
            architecture = arch_overrides[name]
        lines.append(f"{name}\t{version}\t{architecture}\tii ")
    return "\n".join(lines) + "\n"


def test_runtime_repair_optional_architecture_mismatch_is_not_a_match(tmp_path):
    catalog = make_catalog()
    manifest, direct, versions, source_inputs = _signed_inputs(tmp_path)
    row = next(item for item in direct.values() if item["architecture"] == "all")
    wrong_arch = "amd64"
    runner = FakeRunner()
    runner.stdout = _signed_dpkg_stdout(
        catalog, direct, versions, arch_overrides={row["package"]: wrong_arch},
    )
    result = q.app_pack_version_readback(
        catalog, versions_path=SIGNED_TSV_PATH, manifest_pin_source=source_inputs,
        catalog_sha256=hashlib.sha256(REAL_CATALOG_PATH.read_bytes()).hexdigest(), runner=runner,
    )
    observed = row_by_name(result, row["package"])
    assert observed["match"] != "MATCH"
    assert observed["expected_architecture"] == "all"
    assert observed["architecture"] == wrong_arch
    assert result["status"] != "PASS"


def test_runtime_repair_duplicate_normalized_multiarch_identity_is_rejected():
    text = (
        "libfoo:amd64\t1.0-1\tamd64\tii \n"
        "libfoo:i386\t1.0-1\ti386\tii \n"
    )
    with pytest.raises(ValueError, match="duplicate|ambiguous"):
        q.parse_dpkg_identity(text)


def test_runtime_repair_conflicting_pinned_architecture_is_a_failure(readback):
    readback.runner.stdout = build_dpkg_stdout(
        readback.catalog, readback.tsv_versions, arch_overrides={"atril": "all"},
    )
    result = readback.invoke()

    row = row_by_name(result, "atril")
    assert row["match"] == "MISMATCH"
    assert row["expected_architecture"] == "amd64"
    assert row["architecture"] == "all"
    assert result["status"] == "FAIL"


def test_runtime_repair_persistence_preparation_is_not_two_boot_acceptance(monkeypatch, tmp_path):
    state_root = tmp_path / "state"
    documents = tmp_path / "Documents"
    documents.mkdir()
    themes = tmp_path / ".themes"
    themes.mkdir()
    stylesheet = tmp_path / "base.css"
    stylesheet.write_text("/* approved fixture base */\n", encoding="utf-8")
    monkeypatch.setattr(q.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(q, "_persistence_root", lambda: state_root)
    monkeypatch.setattr(q, "_boot_id", lambda: "boot-baseline")
    monkeypatch.setattr(q, "_read_text", lambda path: "machine-baseline")
    saved_properties = {}
    def snapshot(channel, property_name):
        return saved_properties.get((channel, property_name), {"status": "PASS", "exists": False})
    def write_property(channel, property_name, value):
        saved_properties[(channel, property_name)] = {"status": "PASS", "exists": True, "value": value["value"]}
        return saved_properties[(channel, property_name)]
    monkeypatch.setattr(q, "_xfconf_snapshot", snapshot)
    monkeypatch.setattr(q, "trusted_theme_stylesheet", lambda *args: stylesheet)
    monkeypatch.setattr(q, "_capture_desktop_screenshot", lambda *args: {"status": "PASS"})
    monkeypatch.setattr(
        q, "_write_xfconf_snapshot",
        write_property,
    )
    monkeypatch.setattr(q, "_gtk_theme_render_check", lambda *args: {"status": "PASS"})
    monkeypatch.setattr(q, "fixture_theme_css", lambda *args: "/* private test fixture */\n")

    result = q.prepare_persistence()

    manifest = json.loads((state_root / "persistence.json").read_text(encoding="utf-8"))
    assert result["status"] == "NOT_CHECKED"
    assert result["preparation_status"] == "PASS"
    assert result["phase"] == "baseline"
    assert result["later_boot_ids_required"] == 2
    assert manifest["status"] == "BASELINE_PREPARED"


def _complete_inventory(catalog):
    return {"status": "PASS", "packages": [
        {"name": item["name"], "state": "INSTALLED", "version": "1.0-1", "dpkg_status": "ii "}
        for item in catalog["entries"]
    ]}


def _passing_features():
    return {
        "yara": {"status": "PASS"}, "nmap": {"status": "PASS"},
        "tshark": {"status": "PASS"}, "suricata": {"status": "PASS"},
        "development": {name: {"status": "PASS"} for name in ("ripgrep", "find", "jq", "git_build")},
    }


def test_runtime_repair_required_feature_not_checked_cannot_aggregate_pass():
    catalog = make_catalog()
    optional = {
        "pack_installation": {"status": "PASS"},
        "package_inventory_after_packs": _complete_inventory(catalog),
        "all_226_selections_installed": {"status": "PASS"},
        "installed_tool_features": _passing_features(),
        "suricata_ruleset": {"status": "NOT_READY"},
    }
    optional["installed_tool_features"]["yara"] = {"status": "NOT_CHECKED"}
    result = q.aggregate_receipt_status(
        {"required_fixture": {"status": "PASS"}}, optional,
        install_packs=True, include_ai=False, persistence_requested=False,
    )
    assert result["status"] != "PASS"
    assert any("yara" in name for name in result["opt_in_failures"])


def test_runtime_repair_missing_mandatory_feature_cannot_aggregate_pass():
    catalog = make_catalog()
    features = _passing_features()
    del features["nmap"]
    result = q.aggregate_receipt_status(
        {"required_fixture": {"status": "PASS"}},
        {"pack_installation": {"status": "PASS"},
         "package_inventory_after_packs": _complete_inventory(catalog),
         "all_226_selections_installed": {"status": "PASS"},
         "installed_tool_features": features, "suricata_ruleset": {"status": "NOT_READY"}},
        install_packs=True, include_ai=False, persistence_requested=False,
    )
    assert result["status"] != "PASS"
    assert any("nmap" in name for name in result["opt_in_failures"])


@pytest.mark.parametrize("first_error", [KeyboardInterrupt, RuntimeError])
def test_runtime_repair_command_cleans_process_group_on_exception(monkeypatch, first_error):
    events = []
    class FakeProc:
        pid = 71321
        returncode = None
        calls = 0
        timeouts = []
        def communicate(self, timeout=None):
            self.timeouts.append(timeout)
            self.calls += 1
            if self.calls == 1:
                if first_error is RuntimeError:
                    raise RuntimeError("cancel")
                raise KeyboardInterrupt()
            return ("captured", "")
    proc = FakeProc()
    monkeypatch.setattr(q.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(q.os, "killpg", lambda pid, sig: events.append((pid, sig)), raising=False)
    with pytest.raises(first_error):
        q.command(["mock-command"], timeout=1)
    assert events == [(proc.pid, q.signal.SIGTERM)]
    assert proc.calls == 2
    assert proc.timeouts == [1, q.PROCESS_GROUP_CLEANUP_WAIT_SECONDS]


def test_runtime_repair_command_preserves_original_exception_if_cleanup_fails(monkeypatch):
    events = []
    class FakeProc:
        pid = 71323
        returncode = None
        calls = 0
        def communicate(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise KeyboardInterrupt()
            raise RuntimeError("cleanup transport failed")
    proc = FakeProc()
    monkeypatch.setattr(q.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(q.os, "killpg", lambda pid, sig: events.append((pid, sig)), raising=False)
    with pytest.raises(KeyboardInterrupt):
        q.command(["mock-command"], timeout=1)
    assert events == [(proc.pid, q.signal.SIGTERM)]
    assert proc.calls == 2


def test_runtime_repair_command_escalates_after_bounded_term_wait(monkeypatch):
    events = []
    class FakeProc:
        pid = 71322
        returncode = None
        calls = 0
        timeouts = []
        def communicate(self, timeout=None):
            self.timeouts.append(timeout)
            self.calls += 1
            if self.calls == 1:
                raise KeyboardInterrupt()
            if self.calls == 2:
                raise q.subprocess.TimeoutExpired(["mock-command"], timeout)
            return ("captured", "")
    proc = FakeProc()
    monkeypatch.setattr(q.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(q.os, "killpg", lambda pid, sig: events.append((pid, sig)), raising=False)
    with pytest.raises(KeyboardInterrupt):
        q.command(["mock-command"], timeout=1)
    assert events == [(proc.pid, q.signal.SIGTERM), (proc.pid, getattr(q.signal, "SIGKILL", 9))]
    assert proc.calls == 3
    assert proc.timeouts == [1, q.PROCESS_GROUP_CLEANUP_WAIT_SECONDS, q.PROCESS_GROUP_CLEANUP_WAIT_SECONDS]


def test_runtime_repair_main_uses_post_install_readback_for_final_status(monkeypatch, tmp_path):
    catalog = make_catalog()
    events = []
    empty = {"status": "PASS", "packages": [], "installed_count": 30}
    full = _complete_inventory(catalog) | {"installed_count": 226}
    readbacks = [
        {"status": "NOT_CHECKED", "detail": "optional packs absent before install"},
        {"status": "PASS", "detail": "post-install exact 226 readback"},
    ]
    def inventory(_catalog):
        events.append("inventory")
        return empty if events.count("inventory") == 1 else full
    def readback(_catalog):
        events.append("readback")
        return readbacks.pop(0)
    monkeypatch.setattr(q, "host_snapshot", lambda: {"preflight": {"status": "PASS"}, "uid": 1000,
                                                      "username": "herizon", "hostname": "fixture", "boot_id": "boot"})
    monkeypatch.setattr(q, "_receipt_paths", lambda _arg: (tmp_path / "receipt.json", tmp_path / "diagnostics.log"))
    monkeypatch.setattr(q, "_read_catalog", lambda: catalog)
    monkeypatch.setattr(q, "cli_status", lambda: {"status": "PASS"})
    monkeypatch.setattr(q, "cli_selftest", lambda: {"status": "PASS"})
    monkeypatch.setattr(q, "package_inventory", inventory)
    monkeypatch.setattr(q, "app_pack_version_readback", readback)
    monkeypatch.setattr(q, "default_assistance_state", lambda _uid: {"status": "PASS"})
    monkeypatch.setattr(q, "current_panel_settings", lambda: {"status": "PASS"})
    monkeypatch.setattr(q, "install_optional_packs", lambda _catalog: (events.append("install") or {"status": "PASS"}))
    monkeypatch.setattr(q, "feature_checks", lambda: (_passing_features(), {"status": "NOT_READY"}))
    monkeypatch.setattr(q, "authentication_configuration", lambda _user: {})
    exit_code = q.main(["--install-packs", "--output", str(tmp_path / "requested-receipt.json")])
    receipt = json.loads((tmp_path / "receipt.json").read_text(encoding="utf-8"))
    assert exit_code == 0
    assert events.index("install") < max(i for i, value in enumerate(events) if value == "readback")
    assert receipt["required"]["app_pack_versions_readback"]["status"] == "PASS"
    assert receipt["optional"]["app_pack_versions_readback_before_packs"]["status"] == "NOT_CHECKED"



def _signed_readback_args(tmp_path):
    catalog = make_catalog()
    manifest, direct, versions, source_inputs = _signed_inputs(tmp_path)
    runner = FakeRunner()
    runner.stdout = _signed_dpkg_stdout(catalog, direct, versions)
    return catalog, manifest, direct, versions, source_inputs, runner


def test_runtime_repair_approved_signed_fixture_has_complete_226_row_readback(tmp_path):
    catalog = make_catalog()
    manifest_bytes = SIGNED_MANIFEST_PATH.read_bytes()
    tsv_bytes = SIGNED_TSV_PATH.read_bytes()
    catalog_bytes = REAL_CATALOG_PATH.read_bytes()
    assert hashlib.sha256(catalog_bytes).hexdigest() == ACCEPTED_CATALOG_SHA256
    assert hashlib.sha256(tsv_bytes).hexdigest() == ACCEPTED_TSV_SHA256
    assert len(tsv_bytes) == 6504
    assert hashlib.sha256(manifest_bytes).hexdigest() == ACCEPTED_MANIFEST_SHA256

    manifest, direct, versions, source_inputs = _signed_inputs(tmp_path)
    assert len(direct) == 196
    assert len(versions) == 196
    assert source_inputs.is_file()
    assert json.loads(source_inputs.read_text(encoding="utf-8"))["frozen_app_pack_cache"]["manifest_sha256"] == ACCEPTED_MANIFEST_SHA256

    runner = FakeRunner()
    runner.stdout = _signed_dpkg_stdout(catalog, direct, versions)
    result = q.app_pack_version_readback(
        catalog, versions_path=SIGNED_TSV_PATH, manifest_pin_source=source_inputs,
        catalog_sha256=ACCEPTED_CATALOG_SHA256, runner=runner,
    )

    assert result["status"] == "PASS"
    assert result["counts"]["row_count"] == 226
    assert result["counts"]["total"] == 226
    assert result["counts"]["complete_226"] is True
    assert result["hash_binding"]["catalog_sha256"] == ACCEPTED_CATALOG_SHA256
    assert result["hash_binding"]["tsv_sha256"] == ACCEPTED_TSV_SHA256
    assert result["hash_binding"]["manifest_sha256"] == ACCEPTED_MANIFEST_SHA256
    assert all(row["match"] == "MATCH" for row in result["rows"])
    assert len(runner.calls) == 1


def test_runtime_repair_lf_normalized_catalog_digest_is_not_accepted(tmp_path):
    catalog, _, _, _, source_inputs, runner = _signed_readback_args(tmp_path)
    raw_catalog = REAL_CATALOG_PATH.read_bytes()
    assert raw_catalog.count(b"\r\n") > 0
    normalized = raw_catalog.replace(b"\r\n", b"\n")
    normalized_sha256 = hashlib.sha256(normalized).hexdigest()
    assert normalized_sha256 != ACCEPTED_CATALOG_SHA256

    result = q.app_pack_version_readback(
        catalog, versions_path=SIGNED_TSV_PATH, manifest_pin_source=source_inputs,
        catalog_sha256=normalized_sha256, runner=runner,
    )

    assert result["status"] == "NOT_CHECKED"
    assert result["hash_binding"]["catalog_sha256"] == ACCEPTED_CATALOG_SHA256
    assert runner.calls == []


def test_runtime_repair_catalog_pin_mismatch_is_not_checked_before_dpkg(tmp_path):
    catalog, _, _, _, source_inputs, runner = _signed_readback_args(tmp_path)
    result = q.app_pack_version_readback(
        catalog, versions_path=SIGNED_TSV_PATH, manifest_pin_source=source_inputs,
        catalog_sha256="00" * 32, runner=runner,
    )
    assert result["status"] == "NOT_CHECKED"
    assert runner.calls == []


def test_runtime_repair_tsv_pin_mismatch_is_not_checked_before_dpkg(tmp_path):
    catalog, manifest, direct, versions, source_inputs, runner = _signed_readback_args(tmp_path)
    text = SIGNED_TSV_PATH.read_text(encoding="utf-8")
    first_data = text.splitlines()[1]
    pack, name, version = first_data.split("\t")
    forged_text = text.replace(first_data, f"{pack}\t{name}\t{version}.9", 1)
    forged_tsv = tmp_path / "changed-version.tsv"
    forged_tsv.write_bytes(forged_text.encode("utf-8"))
    forged_versions = q.parse_versions_tsv(forged_text, optional_keys(catalog))
    runner.stdout = _signed_dpkg_stdout(catalog, direct, forged_versions)
    result = q.app_pack_version_readback(
        catalog, versions_path=forged_tsv, manifest_pin_source=source_inputs,
        catalog_sha256=ACCEPTED_CATALOG_SHA256, runner=runner,
    )
    assert result["status"] == "NOT_CHECKED"
    assert runner.calls == []


def test_runtime_repair_manifest_pin_mismatch_is_not_checked_before_dpkg(tmp_path):
    catalog, manifest, direct, versions, _, runner = _signed_readback_args(tmp_path)
    source_inputs = tmp_path / "arbitrary-source-inputs.json"
    source_inputs.write_text(json.dumps({"frozen_app_pack_cache": {
        "manifest_sha256": "ef" * 32,
    }}), encoding="utf-8")
    result = q.app_pack_version_readback(
        catalog, versions_path=SIGNED_TSV_PATH, manifest_pin_source=source_inputs,
        catalog_sha256=ACCEPTED_CATALOG_SHA256, runner=runner,
    )
    assert result["status"] == "NOT_CHECKED"
    assert result["hash_binding"]["manifest_sha256"] == "ef" * 32
    assert runner.calls == []


def test_runtime_repair_missing_manifest_pin_prevents_dpkg_query(tmp_path):
    catalog = make_catalog()
    runner = FakeRunner()
    result = q.app_pack_version_readback(
        catalog, versions_path=SIGNED_TSV_PATH,
        manifest_pin_source=tmp_path / "absent-source-inputs.json", runner=runner,
    )
    assert result["status"] == "NOT_CHECKED"
    assert runner.calls == []


def _passing_install_optional(catalog, *, ruleset_status):
    return {
        "pack_installation": {"status": "PASS"},
        "package_inventory_after_packs": _complete_inventory(catalog),
        "all_226_selections_installed": {"status": "PASS"},
        "installed_tool_features": _passing_features(),
        "suricata_ruleset": {"status": ruleset_status},
    }


@pytest.mark.parametrize("ruleset_status", ["NOT_READY", "NOT_CHECKED"])
def test_runtime_repair_allowed_production_ruleset_readiness_stays_separate(ruleset_status):
    catalog = make_catalog()
    result = q.aggregate_receipt_status(
        {"required_fixture": {"status": "PASS"}},
        _passing_install_optional(catalog, ruleset_status=ruleset_status),
        install_packs=True, include_ai=False, persistence_requested=False,
    )
    assert result["status"] == "PASS"
    assert "suricata_ruleset" not in result["opt_in_failures"]


@pytest.mark.parametrize("ruleset", [None, {"status": "PASS"}, {"status": "FAIL"}, {"status": "UNKNOWN"}, {}])
def test_runtime_repair_missing_or_forged_production_ruleset_readiness_blocks_pass(ruleset):
    catalog = make_catalog()
    optional = _passing_install_optional(catalog, ruleset_status="NOT_READY")
    if ruleset is None:
        del optional["suricata_ruleset"]
    else:
        optional["suricata_ruleset"] = ruleset
    result = q.aggregate_receipt_status(
        {"required_fixture": {"status": "PASS"}}, optional,
        install_packs=True, include_ai=False, persistence_requested=False,
    )
    assert result["status"] == "FAIL"
    assert "suricata_ruleset" in result["opt_in_failures"]
