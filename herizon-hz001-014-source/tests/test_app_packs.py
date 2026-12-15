"""Tests for the offline app-pack catalog API and the frozen version table.

Covers:
- the stable catalog API (load_catalog / list_packs / packages_for_pack),
- the app-pack-versions.tsv contract shared with install_frozen_app_pack_cache
  (UTF-8, canonical LF, exact header, 3-column rows, known packs, valid tokens,
  no duplicates, exact key set vs the catalog's optional direct entries),
- the pinned install_pack argv (apt-get pinned offline, name=version per pack)
  and its fail-closed behavior.
"""

import json
import os
from pathlib import Path

import pytest

from li import app_packs


@pytest.fixture(autouse=True)
def _task_local_service_policy_paths(tmp_path, monkeypatch):
    policy = tmp_path / "task-local" / "usr" / "sbin" / "policy-rc.d"
    lock = tmp_path / "task-local" / "run" / "lock" / "herizon-app-pack-policy.lock"
    policy.parent.mkdir(parents=True)
    lock.parent.mkdir(parents=True)
    monkeypatch.setattr(app_packs, "SERVICE_POLICY_PATH", policy, raising=False)
    monkeypatch.setattr(app_packs, "SERVICE_POLICY_LOCK_PATH", lock, raising=False)
    monkeypatch.setattr(app_packs, "_process_uid", lambda: 0, raising=False)
    monkeypatch.setattr(app_packs, "_stat_uid", lambda st: 0, raising=False)
    monkeypatch.setattr(app_packs, "_stat_mode", lambda st: 0o755, raising=False)
    monkeypatch.setattr(app_packs, "_set_root_owner", lambda fd: None, raising=False)
    monkeypatch.setattr(app_packs, "_set_file_mode", lambda fd, mode: None, raising=False)
    monkeypatch.setattr(app_packs, "_set_path_mode", lambda path, mode: None, raising=False)
    monkeypatch.setattr(app_packs, "_LOCK_MODE", 0o755, raising=False)
    monkeypatch.setattr(app_packs, "_POLICY_STAGING_MODE", 0o755, raising=False)


CATALOG = Path(__file__).resolve().parents[1] / "os_image" / "app_catalog.json"

# Real frozen rows from the signed candidate release
# vm-lab/releases/1.2.0/candidate-20261006-r1/app-pack-versions.tsv (header
# "pack\tpackage\tversion" excluded). 196 rows; versions keep Debian epochs.
REAL_TSV_ROWS = [
    ('office', 'libreoffice-writer', '4:25.2.3-2+deb13u8'),
    ('office', 'libreoffice-calc', '4:25.2.3-2+deb13u8'),
    ('office', 'libreoffice-impress', '4:25.2.3-2+deb13u8'),
    ('office', 'libreoffice-draw', '4:25.2.3-2+deb13u8'),
    ('office', 'libreoffice-math', '4:25.2.3-2+deb13u8'),
    ('office', 'libreoffice-gtk3', '4:25.2.3-2+deb13u8'),
    ('office', 'libreoffice-help-en-us', '4:25.2.3-2+deb13u8'),
    ('office', 'hunspell-en-us', '1:2020.12.07-4'),
    ('office', 'hyphen-en-us', '2.8.8-7'),
    ('office', 'mythes-en-us', '1:25.2.3-1'),
    ('office', 'abiword', '3.0.6~dfsg-1'),
    ('office', 'gnumeric', '1.12.57-1.1+b1'),
    ('creative', 'gimp', '3.0.4-3+deb13u11'),
    ('creative', 'inkscape', '1.4-6'),
    ('creative', 'krita', '1:5.2.9+dfsg-1+deb13u1'),
    ('creative', 'blender', '4.3.2+dfsg-2'),
    ('creative', 'darktable', '5.0.1-2'),
    ('creative', 'shotwell', '0.32.10-1'),
    ('creative', 'mypaint', '2.0.1-12'),
    ('creative', 'audacity', '3.7.3+dfsg-1'),
    ('creative', 'ardour', '1:8.12.0+ds-1'),
    ('creative', 'kdenlive', '24.12.3-2+deb13u1'),
    ('creative', 'shotcut', '25.03.29+ds-1'),
    ('creative', 'pitivi', '2023.03-2+b1'),
    ('creative', 'handbrake', '1.9.2+ds1-1'),
    ('creative', 'imagemagick', '8:7.1.1.43+dfsg1-1+deb13u12'),
    ('creative', 'ffmpeg', '7:7.1.5-0+deb13u1'),
    ('creative', 'obs-studio', '30.2.3+dfsg-3'),
    ('creative', 'simplescreenrecorder', '0.4.4-6'),
    ('creative', 'scribus', '1.6.3+dfsg-0.2+b2'),
    ('creative', 'dia', '0.98+git20250126-2'),
    ('creative', 'freecad', '1.0.0+dfsg-8+deb13u3'),
    ('creative', 'meshlab', '2022.02+dfsg1-1'),
    ('creative', 'openscad', '2021.01-8'),
    ('creative', 'fontforge', '1:20230101~dfsg-4+b1'),
    ('creative', 'font-manager', '0.9.4-2'),
    ('creative', 'gcolor3', '2.4.0-2+b1'),
    ('creative', 'flameshot', '12.1.0+ds-2'),
    ('development', 'git', '1:2.47.3-0+deb13u1'),
    ('development', 'gitk', '1:2.47.3-0+deb13u1'),
    ('development', 'git-gui', '1:2.47.3-0+deb13u1'),
    ('development', 'build-essential', '12.12'),
    ('development', 'gcc', '4:14.2.0-1'),
    ('development', 'g++', '4:14.2.0-1'),
    ('development', 'make', '4.4.1-2'),
    ('development', 'cmake', '3.31.6-2'),
    ('development', 'meson', '1.7.0-1'),
    ('development', 'ninja-build', '1.12.1-1'),
    ('development', 'pkg-config', '1.8.1-4'),
    ('development', 'gdb', '16.3-1'),
    ('development', 'valgrind', '1:3.24.0-3'),
    ('development', 'strace', '6.13+ds-1'),
    ('development', 'ltrace', '0.7.91~git20230705.8eabf68-4+b1'),
    ('development', 'python3', '3.13.5-1'),
    ('development', 'python3-venv', '3.13.5-1'),
    ('development', 'python3-pip', '25.1.1+dfsg-1'),
    ('development', 'python3-dev', '3.13.5-1'),
    ('development', 'python3-tk', '3.13.5-1'),
    ('development', 'python3-pytest', '8.3.5-2'),
    ('development', 'python3-pyside6.qtwidgets', '6.8.2.1-4'),
    ('development', 'nodejs', '20.19.2+dfsg-1+deb13u3'),
    ('development', 'npm', '9.2.0~ds1-3'),
    ('development', 'default-jdk', '2:1.21-76'),
    ('development', 'rustc', '1.85.1+dfsg1-1+deb13u1'),
    ('development', 'cargo', '1.85.1+dfsg1-1+deb13u1'),
    ('development', 'golang-go', '2:1.24~2'),
    ('development', 'sqlite3', '3.46.1-7+deb13u2'),
    ('development', 'sqlitebrowser', '3.13.0-1+b1'),
    ('development', 'meld', '3.22.3-1'),
    ('development', 'geany', '2.0-2'),
    ('development', 'vim', '2:9.1.1230-2'),
    ('development', 'emacs-nox', '1:30.1+1-6+deb13u1'),
    ('development', 'shellcheck', '0.10.0-1'),
    ('development', 'fd-find', '10.2.0-1+b5'),
    ('development', 'ripgrep', '14.1.1-1+b4'),
    ('development', 'fzf', '0.60.3-1+b2'),
    ('development', 'bat', '0.25.0-2+b2'),
    ('development', 'neovim', '0.10.4-8'),
    ('development', 'jq', '1.7.1-6+deb13u4'),
    ('development', 'git-lfs', '3.6.1-1+deb13u1'),
    ('development', 'btop', '1.3.2-0.1'),
    ('development', 'pipx', '1.7.1-1'),
    ('development', 'just', '1.40.0-1+b1'),
    ('development', 'zoxide', '0.9.7-1+b1'),
    ('internet', 'chromium', '154.0.8037.92-1~deb13u1'),
    ('internet', 'chromium-l10n', '154.0.8037.92-1~deb13u1'),
    ('internet', 'thunderbird', '1:140.17.0esr-1~deb13u1'),
    ('internet', 'evolution', '3.56.2-0+deb13u1'),
    ('internet', 'filezilla', '3.68.1-1'),
    ('internet', 'remmina', '1.4.39+dfsg-1+deb13u1'),
    ('internet', 'tigervnc-viewer', '1.15.0+dfsg-2.1~deb13u1'),
    ('internet', 'freerdp3-x11', '3.15.0+dfsg-2.1+deb13u3'),
    ('internet', 'transmission-gtk', '4.1.0~beta2+dfsg-3+deb13u2'),
    ('internet', 'qbittorrent', '5.1.0-2'),
    ('internet', 'hexchat', '2.16.2-1+b6'),
    ('internet', 'pidgin', '2.14.14-1'),
    ('internet', 'nheko', '0.12.0+~0.10.0+~1.0.0+~0.3.1-4+b4'),
    ('internet', 'curl', '8.14.1-2+deb13u5'),
    ('internet', 'wget', '1.25.0-2'),
    ('internet', 'aria2', '1.37.0+debian-3'),
    ('internet', 'openssh-client', '1:10.0p1-7+deb13u4'),
    ('internet', 'wireguard-tools', '1.0.20210914-3'),
    ('internet', 'openvpn', '2.6.14-1+deb13u3'),
    ('internet', 'network-manager-openvpn', '1.12.3-1~deb13u1'),
    ('internet', 'network-manager-openvpn-gnome', '1.12.3-1~deb13u1'),
    ('media', 'vlc', '3.0.24-0+deb13u1'),
    ('media', 'mpv', '0.40.0-3+deb13u1'),
    ('media', 'parole', '4.18.2-1'),
    ('media', 'rhythmbox', '3.4.8-1+b1'),
    ('media', 'quodlibet', '4.6.0-6'),
    ('media', 'clementine', '1.4.1+git27-g658f34ec4+dfsg-3'),
    ('media', 'strawberry', '1.2.10-2'),
    ('media', 'playerctl', '2.4.1-3'),
    ('media', 'pulseaudio-utils', '17.0+dfsg1-2+b1'),
    ('media', 'pipewire-audio', '1.4.2-1'),
    ('media', 'wireplumber', '0.5.8-2'),
    ('media', 'brasero', '3.12.3-4'),
    ('media', 'asunder', '3.0.1+ds-1+b1'),
    ('media', 'sound-juicer', '3.40.0-3'),
    ('media', 'cheese', '44.1-5'),
    ('media', 'guvcview', '2.2.1-1'),
    ('media', 'handbrake-cli', '1.9.2+ds1-1'),
    ('accessibility', 'orca', '48.1-1+deb13u2'),
    ('accessibility', 'onboard', '1.4.1-10'),
    ('accessibility', 'espeak-ng', '1.52.0+dfsg-5'),
    ('accessibility', 'speech-dispatcher', '0.12.0-5'),
    ('accessibility', 'fonts-noto-core', '20201225-2'),
    ('accessibility', 'fonts-noto-color-emoji', '2.051-0+deb13u1'),
    ('accessibility', 'fonts-noto-cjk', '1:20240730+repack1-1'),
    ('accessibility', 'fonts-noto-extra', '20201225-2'),
    ('accessibility', 'fonts-opendyslexic', '20160623-4'),
    ('accessibility', 'maliit-keyboard', '2.3.1-6'),
    ('accessibility', 'at-spi2-core', '2.56.2-1+deb13u2'),
    ('accessibility', 'magnus', '1:1.0.3-4'),
    ('accessibility', 'yasr', '0.6.9-11+b1'),
    ('accessibility', 'festival', '1:2.5.0-11'),
    ('accessibility', 'festvox-kallpc16k', '2.4-1'),
    ('accessibility', 'speechd-up', '0.5~20110719-15'),
    ('system', 'synaptic', '0.91.7'),
    ('system', 'gdebi', '0.9.5.8'),
    ('system', 'apt-file', '3.3'),
    ('system', 'debfoster', '2.8-1'),
    ('system', 'ncdu', '1.22-1'),
    ('system', 'baobab', '48.0-2+b1'),
    ('system', 'gparted', '1.6.0-2'),
    ('system', 'gnome-disk-utility', '46.1-2+b1'),
    ('system', 'timeshift', '24.06.6-2'),
    ('system', 'deja-dup', '45.2-3+b1'),
    ('system', 'bleachbit', '4.6.2-2'),
    ('system', 'gufw', '24.04.0-3'),
    ('system', 'ufw', '0.36.2-9'),
    ('games', 'aisleriot', '1:3.22.35-1'),
    ('games', 'gnome-mahjongg', '1:48.1-2+b1'),
    ('games', 'gnome-mines', '1:48.1-2+b1'),
    ('games', 'gnome-sudoku', '1:48.1-1'),
    ('games', 'gnome-chess', '1:48.0-1+b1'),
    ('games', 'gnome-klotski', '1:3.38.2-4+b1'),
    ('games', 'gnome-nibbles', '1:4.2.2-1'),
    ('games', 'gnome-robots', '1:41.2-2'),
    ('games', 'gnome-taquin', '3.38.1-4'),
    ('games', 'gnome-tetravex', '1:3.38.2-5'),
    ('games', 'gnome-2048', '3.38.2-5+b1'),
    ('games', 'supertuxkart', '1.4+dfsg-5+b1'),
    ('games', 'wesnoth', '1:1.18.5-1'),
    ('games', 'minetest', '5.10.0+dfsg-5+deb13u1'),
    ('games', '0ad', '0.27.0-2+b1'),
    ('science', 'octave-image', '2.16.0-2'),
    ('science', 'octave-signal', '1.4.6-1'),
    ('science', 'r-base', '4.5.0-3'),
    ('science', 'r-cran-ggplot2', '3.5.1+dfsg-1'),
    ('science', 'r-cran-dplyr', '1.1.4-4'),
    ('science', 'gnuplot', '6.0.2+dfsg1-1'),
    ('science', 'python3-numpy', '1:2.2.4+ds-1'),
    ('science', 'python3-scipy', '1.15.3-1'),
    ('science', 'python3-matplotlib', '3.10.1+dfsg1-4'),
    ('science', 'python3-sympy', '1.13.3-5'),
    ('science', 'maxima', '5.47.0-7'),
    ('science', 'wxmaxima', '24.02.1-1+b2'),
    ('science', 'qgis', '3.40.6+dfsg-1'),
    ('science', 'octave', '9.4.0-1'),
    ('science', 'octave-control', '4.1.1-1'),
    ('cybersecurity', 'nmap', '7.98+dfsg-1~bpo13+1'),
    ('cybersecurity', 'wireshark', '4.4.19-0+deb13u1'),
    ('cybersecurity', 'tshark', '4.4.19-0+deb13u1'),
    ('cybersecurity', 'tcpdump', '4.99.5-2'),
    ('cybersecurity', 'yara', '4.5.2-1'),
    ('cybersecurity', 'binwalk', '2.4.3+dfsg1-2+deb13u1'),
    ('cybersecurity', 'sleuthkit', '4.12.1+dfsg-3'),
    ('cybersecurity', 'ffuf', '2.1.0-1+b9'),
    ('cybersecurity', 'gobuster', '3.6.0-1+b10'),
    ('cybersecurity', 'bind9-dnsutils', '1:9.20.29-1~deb13u1'),
    ('cybersecurity', 'whois', '5.6.3'),
    ('cybersecurity', 'netcat-openbsd', '1.229-1'),
    ('cybersecurity', 'lynis', '3.1.4-1'),
    ('cybersecurity', 'auditd', '1:4.0.2-2+deb13u1'),
    ('cybersecurity', 'suricata', '1:8.0.7-1~bpo13+1'),
]

# Rows filtered per pack (TSV row order is the install order).
OFFICE_ROWS = [row for row in REAL_TSV_ROWS if row[0] == "office"]
CYBERSECURITY_ROWS = [row for row in REAL_TSV_ROWS if row[0] == "cybersecurity"]


def real_catalog() -> dict:
    return app_packs.load_catalog(CATALOG)


def write_frozen_tsv(root, catalog, rows) -> Path:
    """Write header + rows (pack, package, version) as UTF-8, LF, trailing \\n."""
    assert len(rows) == len({(pack, package) for pack, package, _ in rows})
    lines = ["pack\tpackage\tversion"] + ["\t".join(row) for row in rows]
    path = Path(root) / app_packs.FROZEN_VERSIONS_FILENAME
    # Explicit bytes: text-mode write would translate \n to \r\n on Windows.
    path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    return path


def make_deb_cache(root, pack, names) -> Path:
    """Create <root>/<pack>/ filled with one placeholder .deb per package."""
    archive = Path(root) / pack
    archive.mkdir(parents=True)
    for name in names:
        (archive / f"{name}.deb").touch()
    return archive


def make_runner(calls):
    def runner(command, **kwargs):
        calls.append((command, kwargs))
        return "ok"
    return runner


def install_tokens(command):
    return command[command.index("install") + 1:]


# ---------------------------------------------------------------------------
# Stable catalog API (unchanged behaviour, must keep passing)
# ---------------------------------------------------------------------------


def test_catalog_has_counted_unique_direct_choices_and_explicit_packs():
    catalog = app_packs.load_catalog(CATALOG)
    assert len({entry["name"] for entry in catalog["entries"]}) == catalog['selection_count']
    assert sum(entry["core"] for entry in catalog["entries"]) == 30
    assert {pack["id"] for pack in app_packs.list_packs(catalog)} == set(catalog["packs"])
    assert all(pack["count"] for pack in app_packs.list_packs(catalog))


def test_security_pack_contains_network_analysis_and_defensive_tools():
    selected = set(app_packs.packages_for_pack('cybersecurity'))
    assert {'nmap', 'wireshark', 'tshark', 'tcpdump', 'yara', 'ffuf', 'gobuster', 'sleuthkit'} <= selected


@pytest.mark.parametrize("pack", ["core", "unknown", "office; rm -rf /", ""])
def test_only_named_optional_packs_are_selectable(pack):
    with pytest.raises(ValueError):
        app_packs.packages_for_pack(pack)


def test_catalog_rejects_duplicate_and_non_package_direct_names(tmp_path):
    data = json.loads(CATALOG.read_text(encoding="utf-8"))
    data["entries"][1]["name"] = data["entries"][0]["name"]
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        app_packs.load_catalog(path)
    data["entries"][1]["name"] = "not a package"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="invalid Debian"):
        app_packs.load_catalog(path)


def test_install_fails_closed_when_selected_pack_cache_is_absent(tmp_path):
    with pytest.raises(FileNotFoundError, match="offline cache"):
        app_packs.install_pack("games", cache_root=tmp_path, runner=lambda *a, **k: None)


def test_cyber_pack_uses_the_actual_debian_dns_binary_package():
    names = app_packs.packages_for_pack('cybersecurity')
    assert 'bind9-dnsutils' in names
    assert 'dnsutils' not in names


# ---------------------------------------------------------------------------
# Frozen app-pack-versions.tsv contract (load_frozen_versions)
# ---------------------------------------------------------------------------


def test_load_frozen_versions_keys_match_catalog_optional_entries(tmp_path):
    catalog = real_catalog()
    write_frozen_tsv(tmp_path, catalog, REAL_TSV_ROWS)
    versions = app_packs.load_frozen_versions(cache_root=tmp_path, catalog=catalog)
    optional_keys = [(e["pack"], e["name"]) for e in catalog["entries"] if not e["core"]]
    assert len(REAL_TSV_ROWS) == 196
    assert len(versions) == len(optional_keys) == len(REAL_TSV_ROWS)
    assert set(versions) == set(optional_keys)
    # Row order is preserved: insertion order per pack, TSV order globally.
    assert list(versions) == [(pack, package) for pack, package, _ in REAL_TSV_ROWS]


def test_load_frozen_versions_missing_file_raises_filenotfound(tmp_path):
    with pytest.raises(FileNotFoundError, match="frozen versions table"):
        app_packs.load_frozen_versions(cache_root=tmp_path, catalog=real_catalog())


def test_frozen_table_must_be_utf8(tmp_path):
    catalog = real_catalog()
    path = write_frozen_tsv(tmp_path, catalog, [("office", "libreoffice-writer", "1.0-1")])
    path.write_bytes(path.read_bytes() + b"\x80")
    with pytest.raises(ValueError, match="UTF-8"):
        app_packs.load_frozen_versions(cache_root=tmp_path, catalog=catalog)


def test_frozen_table_with_crlf_is_rejected(tmp_path):
    path = Path(tmp_path) / app_packs.FROZEN_VERSIONS_FILENAME
    path.write_bytes(b"pack\tpackage\tversion\r\noffice\tlibreoffice-writer\t1.0-1\r\n")
    with pytest.raises(ValueError, match="canonical LF"):
        app_packs.load_frozen_versions(cache_root=tmp_path, catalog=real_catalog())


def test_frozen_table_without_trailing_newline_is_rejected(tmp_path):
    catalog = real_catalog()
    path = write_frozen_tsv(tmp_path, catalog, [("office", "libreoffice-writer", "1.0-1")])
    path.write_bytes(path.read_bytes().rstrip(b"\n"))
    with pytest.raises(ValueError, match="canonical LF"):
        app_packs.load_frozen_versions(cache_root=tmp_path, catalog=catalog)


@pytest.mark.parametrize("header", ["pack\tpackage", "PACK\tPACKAGE\tVERSION", "pack package version"])
def test_frozen_table_wrong_header_is_rejected(tmp_path, header):
    path = Path(tmp_path) / app_packs.FROZEN_VERSIONS_FILENAME
    path.write_bytes((header + "\n").encode("utf-8"))
    with pytest.raises(ValueError, match="header"):
        app_packs.load_frozen_versions(cache_root=tmp_path, catalog=real_catalog())


@pytest.mark.parametrize("row", [
    "office\tlibreoffice-writer",                       # 2 columns
    "office\tlibreoffice-writer\t1.0-1\textra",         # 4 columns
])
def test_frozen_table_malformed_row_is_rejected(tmp_path, row):
    path = Path(tmp_path) / app_packs.FROZEN_VERSIONS_FILENAME
    path.write_bytes(("pack\tpackage\tversion\n" + row + "\n").encode("utf-8"))
    with pytest.raises(ValueError, match="row"):
        app_packs.load_frozen_versions(cache_root=tmp_path, catalog=real_catalog())


@pytest.mark.parametrize("pack", ["core", "bogus"])
def test_frozen_table_unknown_pack_is_rejected(tmp_path, pack):
    path = Path(tmp_path) / app_packs.FROZEN_VERSIONS_FILENAME
    path.write_bytes(f"pack\tpackage\tversion\n{pack}\tfoo\t1.0-1\n".encode("utf-8"))
    with pytest.raises(ValueError, match="unknown pack"):
        app_packs.load_frozen_versions(cache_root=tmp_path, catalog=real_catalog())


def test_frozen_table_duplicate_key_is_rejected(tmp_path):
    path = Path(tmp_path) / app_packs.FROZEN_VERSIONS_FILENAME
    path.write_bytes(
        "pack\tpackage\tversion\noffice\tlibreoffice-writer\t1.0-1\noffice\tlibreoffice-writer\t2.0-1\n"
        .encode("utf-8")
    )
    with pytest.raises(ValueError, match="duplicate"):
        app_packs.load_frozen_versions(cache_root=tmp_path, catalog=real_catalog())


def test_frozen_table_extra_package_not_in_catalog_is_rejected(tmp_path):
    catalog = real_catalog()
    rows = OFFICE_ROWS + [("office", "zzz-not-in-catalog", "1.0-1")]
    write_frozen_tsv(tmp_path, catalog, rows)
    with pytest.raises(ValueError, match="differ from catalog"):
        app_packs.load_frozen_versions(cache_root=tmp_path, catalog=catalog)


def test_frozen_table_missing_catalog_package_is_rejected(tmp_path):
    catalog = real_catalog()
    rows = [row for row in OFFICE_ROWS if row[1] != "gnumeric"]
    write_frozen_tsv(tmp_path, catalog, rows)
    with pytest.raises(ValueError, match="differ from catalog"):
        app_packs.load_frozen_versions(cache_root=tmp_path, catalog=catalog)


@pytest.mark.parametrize("pack,package,version", [
    ("office", "libreoffice-writer", "1.0 1"),      # space inside version
    ("office", "libreoffice-writer", "1.0/1"),      # path separator in version
    ("office", "BadPkg", "1.0-1"),                  # uppercase package token
    ("office", "pkg/evil", "1.0-1"),                # path separator in package
])
def test_frozen_table_invalid_tokens_are_rejected(tmp_path, pack, package, version):
    path = Path(tmp_path) / app_packs.FROZEN_VERSIONS_FILENAME
    path.write_bytes(f"pack\tpackage\tversion\n{pack}\t{package}\t{version}\n".encode("utf-8"))
    with pytest.raises(ValueError, match="invalid"):
        app_packs.load_frozen_versions(cache_root=tmp_path, catalog=real_catalog())


# ---------------------------------------------------------------------------
# Pinned install argv (projected new install_pack behaviour)
# ---------------------------------------------------------------------------


def test_install_is_offline_and_uses_only_the_selected_pack(tmp_path):
    catalog = real_catalog()
    office_names = [e["name"] for e in catalog["entries"] if e["pack"] == "office"]
    assert len(office_names) == len(OFFICE_ROWS) == 12
    write_frozen_tsv(tmp_path, catalog, REAL_TSV_ROWS)
    archive = make_deb_cache(tmp_path, "office", office_names)
    calls = []

    result = app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner(calls))
    assert result == "ok"
    command, kwargs = calls[0]

    assert command[:2] == ["apt-get", "--no-download"]
    assert "--no-install-recommends" in command
    assert "--yes" in command  # UI/operator selection has already confirmed.
    assert command[command.index("-o") + 1] == f"Dir::Cache::archives={archive}/"
    # Exactly the pack's pinned rows, in TSV row order, name=version form.
    assert install_tokens(command) == [f"{package}={version}" for _, package, version in OFFICE_ROWS]
    assert kwargs["check"] is True
    assert kwargs["text"] is True
    assert kwargs["env"]["SYSTEMD_OFFLINE"] == "1"
    assert kwargs["env"]["DEBIAN_FRONTEND"] == "noninteractive"


def test_install_argv_is_exact_for_office_and_cybersecurity(tmp_path):
    catalog = real_catalog()
    write_frozen_tsv(tmp_path, catalog, REAL_TSV_ROWS)
    per_pack = {"office": OFFICE_ROWS, "cybersecurity": CYBERSECURITY_ROWS}
    assert len(OFFICE_ROWS) == 12
    assert len(CYBERSECURITY_ROWS) == 15
    for pack, expected_rows in per_pack.items():
        names = [e["name"] for e in catalog["entries"] if e["pack"] == pack]
        assert len(names) == len(expected_rows)
        make_deb_cache(tmp_path, pack, names)
        calls = []
        app_packs.install_pack(pack, catalog=catalog, cache_root=tmp_path, runner=make_runner(calls))
        tokens = install_tokens(calls[0][0])
        assert tokens == [f"{package}={version}" for _, package, version in expected_rows]
        # Every token is pinned (no bare package names) and names match the catalog exactly.
        assert all("=" in token and token.count("=") == 1 for token in tokens)
        assert {token.split("=", 1)[0] for token in tokens} == set(names)
        assert len(tokens) == len(set(token.split("=", 1)[0] for token in tokens))


def test_install_argv_keeps_epoch_versions_verbatim(tmp_path):
    catalog = real_catalog()
    write_frozen_tsv(tmp_path, catalog, REAL_TSV_ROWS)
    for pack in ("office", "accessibility"):
        names = [e["name"] for e in catalog["entries"] if e["pack"] == pack]
        make_deb_cache(tmp_path, pack, names)
    calls = []
    app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner(calls))
    tokens = install_tokens(calls[0][0])
    assert "libreoffice-writer=4:25.2.3-2+deb13u8" in tokens
    calls.clear()
    app_packs.install_pack("accessibility", catalog=catalog, cache_root=tmp_path, runner=make_runner(calls))
    tokens = install_tokens(calls[0][0])
    assert "festival=1:2.5.0-11" in tokens  # colon survives the name=version form.


def test_install_argv_has_no_offline_bypass_or_privilege_escalation(tmp_path):
    catalog = real_catalog()
    write_frozen_tsv(tmp_path, catalog, REAL_TSV_ROWS)
    office_names = [e["name"] for e in catalog["entries"] if e["pack"] == "office"]
    make_deb_cache(tmp_path, "office", office_names)
    calls = []
    app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner(calls))
    command, kwargs = calls[0]

    assert not (set(["update", "upgrade", "dist-upgrade", "download", "sudo",
                     "pkexec", "policy-rc.d", "systemctl", "start"]) & set(command))
    assert "shell" not in kwargs  # no shell=True shell-out path.
    # dpkg receives a minimal environment with no caller secrets or GUI session data.
    assert kwargs["env"] == {
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "DEBIAN_FRONTEND": "noninteractive",
        "SYSTEMD_OFFLINE": "1",
        "HERIZON_APP_PACK_POLICY_TOKEN": kwargs["env"]["HERIZON_APP_PACK_POLICY_TOKEN"],
    }
    joined = " ".join(command)
    assert "Dir::Etc" not in joined
    assert "sourcelist" not in joined  # no index refresh path.


def test_install_fails_closed_when_frozen_table_is_missing(tmp_path):
    catalog = real_catalog()
    office_names = [e["name"] for e in catalog["entries"] if e["pack"] == "office"]
    make_deb_cache(tmp_path, "office", office_names)  # packages present, TSV absent.
    calls = []
    with pytest.raises((FileNotFoundError, ValueError), match="frozen versions table"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner(calls))
    assert calls == []  # must not install bare names.


@pytest.mark.parametrize("rows", [
    [row for row in OFFICE_ROWS if row[1] != "gnumeric"],                     # missing
    OFFICE_ROWS + [("office", "extra-pkgs", "1.0-1")],                        # extra
])
def test_install_fails_closed_when_frozen_table_drifts_from_catalog(tmp_path, rows):
    catalog = real_catalog()
    office_names = [e["name"] for e in catalog["entries"] if e["pack"] == "office"]
    write_frozen_tsv(tmp_path, catalog, rows)
    make_deb_cache(tmp_path, "office", office_names)
    calls = []
    with pytest.raises(ValueError, match="differ from catalog"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner(calls))
    assert calls == []


def test_install_propagates_keyboard_interrupt(tmp_path):
    catalog = real_catalog()
    write_frozen_tsv(tmp_path, catalog, REAL_TSV_ROWS)
    office_names = [e["name"] for e in catalog["entries"] if e["pack"] == "office"]
    make_deb_cache(tmp_path, "office", office_names)

    def cancelling_runner(command, **kwargs):
        raise KeyboardInterrupt()  # operator cancel must not be swallowed.

    with pytest.raises(KeyboardInterrupt):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=cancelling_runner)


def test_install_uses_explicit_versions_without_reading_tsv(tmp_path):
    catalog = real_catalog()
    office_names = [e["name"] for e in catalog["entries"] if e["pack"] == "office"]
    versions = {("office", package): version for _, package, version in OFFICE_ROWS}
    cache_root = tmp_path / "nested" / "cache"
    make_deb_cache(cache_root, "office", office_names)
    calls = []
    app_packs.install_pack(
        "office", catalog=catalog, cache_root=cache_root,
        runner=make_runner(calls), versions=versions,
    )
    assert install_tokens(calls[0][0]) == [f"{package}={version}" for _, package, version in OFFICE_ROWS]
    # The explicit dict bypasses the file: no TSV ever needed.
    assert not (cache_root / app_packs.FROZEN_VERSIONS_FILENAME).exists()

# Private proposal 003: install-time Debian service-start policy guard.

def _policy_install_fixture(tmp_path, monkeypatch):
    catalog = real_catalog()
    write_frozen_tsv(tmp_path, catalog, REAL_TSV_ROWS)
    names = [e["name"] for e in catalog["entries"] if e["pack"] == "office"]
    make_deb_cache(tmp_path, "office", names)
    policy = tmp_path / "trusted" / "usr" / "sbin" / "policy-rc.d"
    lock = tmp_path / "trusted" / "run" / "lock" / "herizon-app-pack-policy.lock"
    policy.parent.mkdir(parents=True)
    lock.parent.mkdir(parents=True)
    monkeypatch.setattr(app_packs, "SERVICE_POLICY_PATH", policy, raising=False)
    monkeypatch.setattr(app_packs, "SERVICE_POLICY_LOCK_PATH", lock, raising=False)
    # Windows cannot prove POSIX UID/mode bits. Simulate root ownership and
    # permission metadata; Linux qualification must exercise real stat values.
    monkeypatch.setattr(app_packs, "_process_uid", lambda: 0, raising=False)
    monkeypatch.setattr(app_packs, "_stat_uid", lambda st: 0, raising=False)
    monkeypatch.setattr(app_packs, "_stat_mode", lambda st: 0o755, raising=False)
    monkeypatch.setattr(app_packs, "_set_root_owner", lambda fd: None, raising=False)
    monkeypatch.setattr(app_packs, "_set_file_mode", lambda fd, mode: None, raising=False)
    monkeypatch.setattr(app_packs, "_LOCK_MODE", 0o755, raising=False)
    monkeypatch.setattr(app_packs, "_POLICY_STAGING_MODE", 0o755, raising=False)
    return catalog, policy, lock


def test_install_owns_temporary_policy_only_during_apt_transaction(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    calls = []
    def runner(command, **kwargs):
        calls.append((command, kwargs))
        assert policy.is_file() and not policy.is_symlink()
        st = policy.stat()
        assert app_packs._stat_uid(st) == 0
        assert app_packs._stat_mode(st) == 0o755
        body = policy.read_text(encoding="utf-8")
        token = kwargs["env"]["HERIZON_APP_PACK_POLICY_TOKEN"]
        assert f'"${{HERIZON_APP_PACK_POLICY_TOKEN-}}" = "{token}"' in body
        assert "exit 101" in body
        assert body.endswith("fi\nexit 0\n")  # unrelated APT has no token, so sees default allow
        assert kwargs["env"]["SYSTEMD_OFFLINE"] == "1"
        return "ok"
    result = app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=runner)
    assert result == "ok" and len(calls) == 1
    assert calls[0][0][:2] == ["apt-get", "--no-download"]
    assert not policy.exists() and not lock.exists()


def test_install_refuses_existing_policy_without_changing_it(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    original = b"#!/bin/sh\n# administrator-owned policy\nexit 0\n"
    policy.write_bytes(original)
    calls = []
    with pytest.raises(RuntimeError, match="policy-rc.d already exists"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner(calls))
    assert policy.read_bytes() == original
    assert not lock.exists() and calls == []


def test_install_refuses_symlink_policy_without_following_it(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    outside = tmp_path / "outside-policy"
    outside.write_bytes(b"leave me unchanged")
    try:
        policy.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("Windows symlink creation is unavailable")
    calls = []
    with pytest.raises(RuntimeError, match="policy-rc.d already exists"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner(calls))
    assert policy.is_symlink() and outside.read_bytes() == b"leave me unchanged"
    assert calls == [] and not lock.exists()


@pytest.mark.parametrize("failure", [None, RuntimeError("apt failed"), KeyboardInterrupt()])
def test_install_cleans_owned_policy_on_success_failure_and_cancel(tmp_path, monkeypatch, failure):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    def runner(command, **kwargs):
        assert policy.exists() and lock.exists()
        if failure is not None:
            raise failure
        return "ok"
    if failure is None:
        assert app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=runner) == "ok"
    else:
        with pytest.raises(type(failure)):
            app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=runner)
    assert not policy.exists() and not lock.exists()


def test_install_refuses_cleanup_if_policy_identity_or_bytes_drift(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    def runner(command, **kwargs):
        policy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        return "ok"
    with pytest.raises(RuntimeError, match="cleanup refused"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=runner)
    assert policy.exists() and policy.read_text(encoding="utf-8") == "#!/bin/sh\nexit 0\n"
    assert not lock.exists()


def test_install_refuses_policy_lock_contention_before_runner(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    lock.write_text("other-herizon-install", encoding="utf-8")
    calls = []
    with pytest.raises(RuntimeError, match="another app-pack install"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner(calls))
    assert lock.read_text(encoding="utf-8") == "other-herizon-install"
    assert not policy.exists() and calls == []


def test_install_does_not_overwrite_policy_created_during_setup_race(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    original_link = app_packs.os.link
    foreign = b"administrator-race-policy"
    def race_link(src, dst, **kwargs):
        policy.write_bytes(foreign)
        return original_link(src, dst, **kwargs)
    monkeypatch.setattr(app_packs.os, "link", race_link)
    calls = []
    with pytest.raises(RuntimeError, match="appeared during setup"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner(calls))
    assert policy.read_bytes() == foreign and not lock.exists() and calls == []
    assert not list(policy.parent.glob(".policy-rc.d.herizon-*.tmp"))


def test_install_refuses_nonroot_before_policy_or_apt(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(app_packs, "_process_uid", lambda: 1000)
    calls = []
    with pytest.raises(RuntimeError, match="requires root authorization"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner(calls))
    assert calls == [] and not policy.exists() and not lock.exists()


def test_policy_parent_symlink_is_rejected_before_transaction(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    trusted = policy.parent.parent
    sbin = policy.parent
    sbin.rmdir()
    outside = tmp_path / "outside-sbin"
    outside.mkdir()
    try:
        sbin.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Windows directory symlink creation is unavailable")
    calls = []
    with pytest.raises(RuntimeError, match="not a real directory"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner(calls))
    assert calls == [] and not lock.exists() and not (outside / "policy-rc.d").exists()


def test_systemd_run_lock_mode_0755_is_a_valid_owned_runtime_parent(tmp_path, monkeypatch):
    path = tmp_path / "run" / "lock"
    path.mkdir(parents=True)
    monkeypatch.setattr(app_packs, "_stat_uid", lambda st: 0)
    monkeypatch.setattr(app_packs, "_stat_mode", lambda st: 0o755)
    app_packs._secure_directory_chain(path)


def test_sticky_shared_1777_runtime_parent_is_accepted_but_nonsticky_0777_is_rejected(tmp_path, monkeypatch):
    path = tmp_path / "run" / "lock"
    path.mkdir(parents=True)
    monkeypatch.setattr(app_packs, "_stat_uid", lambda st: 0)
    monkeypatch.setattr(app_packs, "_stat_mode", lambda st: 0o1777)
    app_packs._secure_directory_chain(path)
    monkeypatch.setattr(app_packs, "_stat_mode", lambda st: 0o777)
    with pytest.raises(RuntimeError, match="writable"):
        app_packs._secure_directory_chain(path)


def test_policy_directory_owner_and_write_permissions_fail_closed(tmp_path, monkeypatch):
    path = tmp_path / "trusted" / "usr" / "sbin"
    path.mkdir(parents=True)
    monkeypatch.setattr(app_packs, "_stat_uid", lambda st: 1000)
    with pytest.raises(RuntimeError, match="not root-owned"):
        app_packs._secure_directory_chain(path)
    monkeypatch.setattr(app_packs, "_stat_uid", lambda st: 0)
    monkeypatch.setattr(app_packs, "_stat_mode", lambda st: 0o777)
    with pytest.raises(RuntimeError, match="writable"):
        app_packs._secure_directory_chain(path)


def test_policy_validator_binds_read_bytes_to_expected_sha(tmp_path, monkeypatch):
    path = tmp_path / "policy-rc.d"
    body = b"#!/bin/sh\nexit 101\n"
    path.write_bytes(body)
    monkeypatch.setattr(app_packs, "_stat_uid", lambda st: 0)
    monkeypatch.setattr(app_packs, "_stat_mode", lambda st: 0o755)
    assert app_packs._validate_root_policy_file(path, __import__("hashlib").sha256(body).hexdigest()) == body
    with pytest.raises(RuntimeError, match="content hash changed"):
        app_packs._validate_root_policy_file(path, "00" * 32)


def test_policy_metadata_validation_requires_root_executable_and_safe_modes(tmp_path, monkeypatch):
    path = tmp_path / "policy-rc.d"
    path.write_bytes(b"#!/bin/sh\nexit 101\n")
    checker = getattr(app_packs, "_validate_root_policy_file", None)
    assert checker is not None, "candidate must validate the actual root-owned executable policy"
    monkeypatch.setattr(app_packs, "_stat_uid", lambda st: 1000, raising=False)
    with pytest.raises(RuntimeError, match="root-owned"):
        checker(path, expected_sha256=None)
    monkeypatch.setattr(app_packs, "_stat_uid", lambda st: 0, raising=False)
    monkeypatch.setattr(app_packs, "_stat_mode", lambda st: 0o644, raising=False)
    with pytest.raises(RuntimeError, match="executable mode"):
        checker(path, expected_sha256=None)


# Independent review 004: current image policy and cleanup edge cases.
def test_install_reuses_exact_root_owned_inherited_canonical_policy(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    canonical = b"#!/bin/sh\nexit 101\n"
    policy.write_bytes(canonical)
    original_identity = (policy.stat().st_dev, policy.stat().st_ino)
    calls = []

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        assert policy.read_bytes() == canonical
        assert (policy.stat().st_dev, policy.stat().st_ino) == original_identity
        assert kwargs["env"].get("HERIZON_APP_PACK_POLICY_TOKEN") is None
        return "ok"

    assert app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=runner) == "ok"
    assert len(calls) == 1
    assert policy.read_bytes() == canonical
    assert (policy.stat().st_dev, policy.stat().st_ino) == original_identity
    assert not lock.exists()


def test_lock_content_drift_is_preserved_and_reported_after_success(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    foreign = b"foreign-lock-drift\n"

    def runner(command, **kwargs):
        lock.write_bytes(foreign)
        return "ok"

    with pytest.raises(RuntimeError, match="cleanup refused"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=runner)
    assert lock.read_bytes() == foreign
    assert not policy.exists()


def test_failed_publication_cleans_only_its_owned_partial_policy(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    original_set_mode = app_packs._set_path_mode

    def fail_mode(path, mode):
        raise OSError("simulated chmod failure after publication")

    monkeypatch.setattr(app_packs, "_set_path_mode", fail_mode)
    with pytest.raises(OSError, match="simulated chmod failure"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner([]))
    assert not policy.exists()
    assert not list(policy.parent.glob(".policy-rc.d.herizon-*.tmp"))
    assert not lock.exists()
    monkeypatch.setattr(app_packs, "_set_path_mode", original_set_mode)


def test_failed_first_policy_lstat_cleans_the_published_owned_link(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    original_lstat = Path.lstat
    injected = False

    def fail_once_after_link(path):
        nonlocal injected
        if path == policy and policy.exists() and not injected:
            injected = True
            raise OSError("injected lstat failure immediately after hard-link publication")
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", fail_once_after_link)
    with pytest.raises(OSError, match="injected lstat failure"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path,
                               runner=make_runner([]))
    assert injected
    assert not policy.exists(), "cleanup must remove only the policy link published by this transaction"
    assert not list(policy.parent.glob(".policy-rc.d.herizon-*.tmp"))
    assert not lock.exists()


def test_install_does_not_forward_caller_credential_environment(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    monkeypatch.setenv("HF_TOKEN", "do-not-forward-this")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "do-not-forward-this-either")
    captured = {}
    def runner(command, **kwargs):
        captured.update(kwargs["env"])
        return "ok"
    app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=runner)
    assert "HF_TOKEN" not in captured
    assert "AWS_SECRET_ACCESS_KEY" not in captured


def test_transaction_file_setup_error_removes_only_its_created_inode(tmp_path, monkeypatch):
    path = tmp_path / "trusted" / "run" / "lock" / "new.lock"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(app_packs, "_stat_uid", lambda st: 0)
    monkeypatch.setattr(app_packs, "_stat_mode", lambda st: 0o600)
    monkeypatch.setattr(app_packs, "_set_root_owner", lambda fd: (_ for _ in ()).throw(OSError("owner setup failed")))
    with pytest.raises(OSError, match="owner setup failed"):
        app_packs._create_owned_file(path, b"owned lock body\n", 0o600)
    assert not path.exists()


def test_transaction_file_cleanup_preserves_replaced_inode_on_setup_error(tmp_path, monkeypatch):
    if os.name == "nt":
        pytest.skip("Windows prevents unlink/replace while the newly created fd is open")
    path = tmp_path / "trusted" / "run" / "lock" / "new.lock"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(app_packs, "_stat_uid", lambda st: 0)
    monkeypatch.setattr(app_packs, "_stat_mode", lambda st: 0o600)
    original = app_packs._set_root_owner
    foreign = b"foreign replacement\n"
    def replace_then_fail(fd):
        original(fd)
        path.unlink()
        path.write_bytes(foreign)
        raise OSError("setup failed after replacement")
    monkeypatch.setattr(app_packs, "_set_root_owner", replace_then_fail)
    with pytest.raises(OSError, match="setup failed after replacement"):
        app_packs._create_owned_file(path, b"owned lock body\n", 0o600)
    assert path.read_bytes() == foreign


def test_inherited_canonical_policy_drift_fails_and_preserves_changed_path(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    canonical = b"#!/bin/sh\nexit 101\n"
    changed = b"#!/bin/sh\n# externally changed during apt\nexit 0\n"
    policy.write_bytes(canonical)
    def runner(command, **kwargs):
        assert kwargs["env"].get("HERIZON_APP_PACK_POLICY_TOKEN") is None
        policy.write_bytes(changed)
        return "ok"
    with pytest.raises(RuntimeError, match="content hash changed"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=runner)
    assert policy.read_bytes() == changed
    assert not lock.exists()

# Gemini 010 findings 5/6: cleanup must cover temporary-unlink failure and
# setup-validation failure without deleting foreign/replaced path identities.
def test_policy_temp_unlink_error_cleans_only_transaction_published_policy(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    original_unlink = Path.unlink
    temp_unlink_failed = False

    def fail_temp_cleanup_once(path, *args, **kwargs):
        nonlocal temp_unlink_failed
        if path.name.startswith(".policy-rc.d.herizon-") and path.suffix == ".tmp" and not temp_unlink_failed:
            temp_unlink_failed = True
            raise OSError("injected temporary unlink failure")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_temp_cleanup_once)
    with pytest.raises(RuntimeError, match="temporary service-policy cleanup failed"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner([]))
    assert temp_unlink_failed
    assert not policy.exists(), "published policy must be removed when its owned temp cleanup fails"
    assert not lock.exists()
    remaining = list(policy.parent.glob(".policy-rc.d.herizon-*.tmp"))
    assert len(remaining) == 1, "failed temp unlink remains visible for diagnosis"


def test_owned_file_setup_validation_failure_removes_same_created_inode(tmp_path, monkeypatch):
    path = tmp_path / "trusted" / "run" / "lock" / "mode-mismatch.lock"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(app_packs, "_stat_uid", lambda st: 0)
    monkeypatch.setattr(app_packs, "_stat_mode", lambda st: 0o644)
    monkeypatch.setattr(app_packs, "_set_root_owner", lambda fd: None)
    monkeypatch.setattr(app_packs, "_set_file_mode", lambda fd, mode: None)
    with pytest.raises(RuntimeError, match="failed ownership/mode validation"):
        app_packs._create_owned_file(path, b"owned lock body\n", 0o600)
    assert not path.exists(), "a failed setup must not strand the exact inode it created"


def test_temp_unlink_error_preserves_replaced_published_policy(tmp_path, monkeypatch):
    catalog, policy, lock = _policy_install_fixture(tmp_path, monkeypatch)
    original_unlink = Path.unlink
    foreign = b"foreign replacement after publication\n"
    injected = False

    def replace_policy_then_fail_temp(path, *args, **kwargs):
        nonlocal injected
        if path.name.startswith(".policy-rc.d.herizon-") and path.suffix == ".tmp" and not injected:
            injected = True
            policy.unlink()
            policy.write_bytes(foreign)
            raise OSError("injected temporary unlink failure after policy replacement")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", replace_policy_then_fail_temp)
    with pytest.raises(RuntimeError, match="temporary service-policy cleanup failed"):
        app_packs.install_pack("office", catalog=catalog, cache_root=tmp_path, runner=make_runner([]))
    assert injected
    assert policy.read_bytes() == foreign
    assert not lock.exists()
