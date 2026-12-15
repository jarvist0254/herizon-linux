"""Bounded qualification for a real Herizon disk installation.

Required checks are read-only apart from Herizon's own temporary self-test.
Optional package installation, model acceptance, and persistence mutations
require separate explicit flags. Network scans and remote package updates are
outside this probe.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import signal
import shutil
import socket
import stat
import struct
import subprocess
import tempfile
import time
import uuid
import zlib
from typing import Any


INSTALLED_MARKER = Path("/etc/herizon/installed")
LIVE_MEDIA_MOUNT = "/run/live/medium"
CATALOG = Path("/opt/herizon/app-packs/catalog.json")
CLI = "/usr/local/bin/herizon"
PACK_HELPER = "/usr/local/bin/herizon-app-pack"
PACK_SOURCE = Path("/opt/herizon/li/app_packs.py")
EXPECTED_SELECTION_COUNT = 226
EXPECTED_CORE_COUNT = 30
EXPECTED_OPTIONAL_COUNT = 196
SURICATA_RULES_PATH = Path("/var/lib/suricata/rules/suricata.rules")
SURICATA_LOCAL_TEST_SID = 9900001
OPTIONAL_PACKS = (
    "office", "creative", "development", "internet", "media",
    "accessibility", "system", "games", "science", "cybersecurity",
)
FROZEN_VERSIONS_FILE = Path("/var/cache/herizon/app-packs/app-pack-versions.tsv")
FROZEN_MANIFEST_PIN_SOURCE = Path("/opt/herizon/source-inputs.json")
FROZEN_CATALOG_SHA256 = "5f6b75637b7cb19a638faeea3b4e71d03138790d7c0a168752c84d386d86aebb"
FROZEN_VERSIONS_SHA256 = "e6117a1406fa0744542f6c1f594525cb400684e7914891148ccbb305027e2b54"
FROZEN_MANIFEST_SHA256 = "8e9802859c7c5ffdf4b276d271958d0347a58d17d718485f4a96f662c8ae1208"
# These exact version/architecture pairs are derived from the hash-pinned signed
# manifest. Runtime readback refuses a catalog/TSV that differs from these pins.
FROZEN_OPTIONAL_EXPECTED: dict[tuple[str, str], dict[str, str]] = {
    ('accessibility', 'at-spi2-core'): {"version": '2.56.2-1+deb13u2', "architecture": 'amd64'},
    ('accessibility', 'espeak-ng'): {"version": '1.52.0+dfsg-5', "architecture": 'amd64'},
    ('accessibility', 'festival'): {"version": '1:2.5.0-11', "architecture": 'amd64'},
    ('accessibility', 'festvox-kallpc16k'): {"version": '2.4-1', "architecture": 'all'},
    ('accessibility', 'fonts-noto-cjk'): {"version": '1:20240730+repack1-1', "architecture": 'all'},
    ('accessibility', 'fonts-noto-color-emoji'): {"version": '2.051-0+deb13u1', "architecture": 'all'},
    ('accessibility', 'fonts-noto-core'): {"version": '20201225-2', "architecture": 'all'},
    ('accessibility', 'fonts-noto-extra'): {"version": '20201225-2', "architecture": 'all'},
    ('accessibility', 'fonts-opendyslexic'): {"version": '20160623-4', "architecture": 'all'},
    ('accessibility', 'magnus'): {"version": '1:1.0.3-4', "architecture": 'all'},
    ('accessibility', 'maliit-keyboard'): {"version": '2.3.1-6', "architecture": 'amd64'},
    ('accessibility', 'onboard'): {"version": '1.4.1-10', "architecture": 'amd64'},
    ('accessibility', 'orca'): {"version": '48.1-1+deb13u2', "architecture": 'all'},
    ('accessibility', 'speech-dispatcher'): {"version": '0.12.0-5', "architecture": 'amd64'},
    ('accessibility', 'speechd-up'): {"version": '0.5~20110719-15', "architecture": 'amd64'},
    ('accessibility', 'yasr'): {"version": '0.6.9-11+b1', "architecture": 'amd64'},
    ('creative', 'ardour'): {"version": '1:8.12.0+ds-1', "architecture": 'amd64'},
    ('creative', 'audacity'): {"version": '3.7.3+dfsg-1', "architecture": 'amd64'},
    ('creative', 'blender'): {"version": '4.3.2+dfsg-2', "architecture": 'amd64'},
    ('creative', 'darktable'): {"version": '5.0.1-2', "architecture": 'amd64'},
    ('creative', 'dia'): {"version": '0.98+git20250126-2', "architecture": 'amd64'},
    ('creative', 'ffmpeg'): {"version": '7:7.1.5-0+deb13u1', "architecture": 'amd64'},
    ('creative', 'flameshot'): {"version": '12.1.0+ds-2', "architecture": 'amd64'},
    ('creative', 'font-manager'): {"version": '0.9.4-2', "architecture": 'amd64'},
    ('creative', 'fontforge'): {"version": '1:20230101~dfsg-4+b1', "architecture": 'amd64'},
    ('creative', 'freecad'): {"version": '1.0.0+dfsg-8+deb13u3', "architecture": 'all'},
    ('creative', 'gcolor3'): {"version": '2.4.0-2+b1', "architecture": 'amd64'},
    ('creative', 'gimp'): {"version": '3.0.4-3+deb13u11', "architecture": 'amd64'},
    ('creative', 'handbrake'): {"version": '1.9.2+ds1-1', "architecture": 'amd64'},
    ('creative', 'imagemagick'): {"version": '8:7.1.1.43+dfsg1-1+deb13u12', "architecture": 'amd64'},
    ('creative', 'inkscape'): {"version": '1.4-6', "architecture": 'amd64'},
    ('creative', 'kdenlive'): {"version": '24.12.3-2+deb13u1', "architecture": 'amd64'},
    ('creative', 'krita'): {"version": '1:5.2.9+dfsg-1+deb13u1', "architecture": 'amd64'},
    ('creative', 'meshlab'): {"version": '2022.02+dfsg1-1', "architecture": 'amd64'},
    ('creative', 'mypaint'): {"version": '2.0.1-12', "architecture": 'amd64'},
    ('creative', 'obs-studio'): {"version": '30.2.3+dfsg-3', "architecture": 'amd64'},
    ('creative', 'openscad'): {"version": '2021.01-8', "architecture": 'amd64'},
    ('creative', 'pitivi'): {"version": '2023.03-2+b1', "architecture": 'amd64'},
    ('creative', 'scribus'): {"version": '1.6.3+dfsg-0.2+b2', "architecture": 'amd64'},
    ('creative', 'shotcut'): {"version": '25.03.29+ds-1', "architecture": 'amd64'},
    ('creative', 'shotwell'): {"version": '0.32.10-1', "architecture": 'amd64'},
    ('creative', 'simplescreenrecorder'): {"version": '0.4.4-6', "architecture": 'amd64'},
    ('cybersecurity', 'auditd'): {"version": '1:4.0.2-2+deb13u1', "architecture": 'amd64'},
    ('cybersecurity', 'bind9-dnsutils'): {"version": '1:9.20.29-1~deb13u1', "architecture": 'amd64'},
    ('cybersecurity', 'binwalk'): {"version": '2.4.3+dfsg1-2+deb13u1', "architecture": 'all'},
    ('cybersecurity', 'ffuf'): {"version": '2.1.0-1+b9', "architecture": 'amd64'},
    ('cybersecurity', 'gobuster'): {"version": '3.6.0-1+b10', "architecture": 'amd64'},
    ('cybersecurity', 'lynis'): {"version": '3.1.4-1', "architecture": 'all'},
    ('cybersecurity', 'netcat-openbsd'): {"version": '1.229-1', "architecture": 'amd64'},
    ('cybersecurity', 'nmap'): {"version": '7.98+dfsg-1~bpo13+1', "architecture": 'amd64'},
    ('cybersecurity', 'sleuthkit'): {"version": '4.12.1+dfsg-3', "architecture": 'amd64'},
    ('cybersecurity', 'suricata'): {"version": '1:8.0.7-1~bpo13+1', "architecture": 'amd64'},
    ('cybersecurity', 'tcpdump'): {"version": '4.99.5-2', "architecture": 'amd64'},
    ('cybersecurity', 'tshark'): {"version": '4.4.19-0+deb13u1', "architecture": 'amd64'},
    ('cybersecurity', 'whois'): {"version": '5.6.3', "architecture": 'amd64'},
    ('cybersecurity', 'wireshark'): {"version": '4.4.19-0+deb13u1', "architecture": 'amd64'},
    ('cybersecurity', 'yara'): {"version": '4.5.2-1', "architecture": 'amd64'},
    ('development', 'bat'): {"version": '0.25.0-2+b2', "architecture": 'amd64'},
    ('development', 'btop'): {"version": '1.3.2-0.1', "architecture": 'amd64'},
    ('development', 'build-essential'): {"version": '12.12', "architecture": 'amd64'},
    ('development', 'cargo'): {"version": '1.85.1+dfsg1-1+deb13u1', "architecture": 'amd64'},
    ('development', 'cmake'): {"version": '3.31.6-2', "architecture": 'amd64'},
    ('development', 'default-jdk'): {"version": '2:1.21-76', "architecture": 'amd64'},
    ('development', 'emacs-nox'): {"version": '1:30.1+1-6+deb13u1', "architecture": 'amd64'},
    ('development', 'fd-find'): {"version": '10.2.0-1+b5', "architecture": 'amd64'},
    ('development', 'fzf'): {"version": '0.60.3-1+b2', "architecture": 'amd64'},
    ('development', 'g++'): {"version": '4:14.2.0-1', "architecture": 'amd64'},
    ('development', 'gcc'): {"version": '4:14.2.0-1', "architecture": 'amd64'},
    ('development', 'gdb'): {"version": '16.3-1', "architecture": 'amd64'},
    ('development', 'geany'): {"version": '2.0-2', "architecture": 'amd64'},
    ('development', 'git'): {"version": '1:2.47.3-0+deb13u1', "architecture": 'amd64'},
    ('development', 'git-gui'): {"version": '1:2.47.3-0+deb13u1', "architecture": 'all'},
    ('development', 'git-lfs'): {"version": '3.6.1-1+deb13u1', "architecture": 'amd64'},
    ('development', 'gitk'): {"version": '1:2.47.3-0+deb13u1', "architecture": 'all'},
    ('development', 'golang-go'): {"version": '2:1.24~2', "architecture": 'amd64'},
    ('development', 'jq'): {"version": '1.7.1-6+deb13u4', "architecture": 'amd64'},
    ('development', 'just'): {"version": '1.40.0-1+b1', "architecture": 'amd64'},
    ('development', 'ltrace'): {"version": '0.7.91~git20230705.8eabf68-4+b1', "architecture": 'amd64'},
    ('development', 'make'): {"version": '4.4.1-2', "architecture": 'amd64'},
    ('development', 'meld'): {"version": '3.22.3-1', "architecture": 'all'},
    ('development', 'meson'): {"version": '1.7.0-1', "architecture": 'all'},
    ('development', 'neovim'): {"version": '0.10.4-8', "architecture": 'amd64'},
    ('development', 'ninja-build'): {"version": '1.12.1-1', "architecture": 'amd64'},
    ('development', 'nodejs'): {"version": '20.19.2+dfsg-1+deb13u3', "architecture": 'amd64'},
    ('development', 'npm'): {"version": '9.2.0~ds1-3', "architecture": 'all'},
    ('development', 'pipx'): {"version": '1.7.1-1', "architecture": 'all'},
    ('development', 'pkg-config'): {"version": '1.8.1-4', "architecture": 'amd64'},
    ('development', 'python3'): {"version": '3.13.5-1', "architecture": 'amd64'},
    ('development', 'python3-dev'): {"version": '3.13.5-1', "architecture": 'amd64'},
    ('development', 'python3-pip'): {"version": '25.1.1+dfsg-1', "architecture": 'all'},
    ('development', 'python3-pyside6.qtwidgets'): {"version": '6.8.2.1-4', "architecture": 'amd64'},
    ('development', 'python3-pytest'): {"version": '8.3.5-2', "architecture": 'all'},
    ('development', 'python3-tk'): {"version": '3.13.5-1', "architecture": 'amd64'},
    ('development', 'python3-venv'): {"version": '3.13.5-1', "architecture": 'amd64'},
    ('development', 'ripgrep'): {"version": '14.1.1-1+b4', "architecture": 'amd64'},
    ('development', 'rustc'): {"version": '1.85.1+dfsg1-1+deb13u1', "architecture": 'amd64'},
    ('development', 'shellcheck'): {"version": '0.10.0-1', "architecture": 'amd64'},
    ('development', 'sqlite3'): {"version": '3.46.1-7+deb13u2', "architecture": 'amd64'},
    ('development', 'sqlitebrowser'): {"version": '3.13.0-1+b1', "architecture": 'amd64'},
    ('development', 'strace'): {"version": '6.13+ds-1', "architecture": 'amd64'},
    ('development', 'valgrind'): {"version": '1:3.24.0-3', "architecture": 'amd64'},
    ('development', 'vim'): {"version": '2:9.1.1230-2', "architecture": 'amd64'},
    ('development', 'zoxide'): {"version": '0.9.7-1+b1', "architecture": 'amd64'},
    ('games', '0ad'): {"version": '0.27.0-2+b1', "architecture": 'amd64'},
    ('games', 'aisleriot'): {"version": '1:3.22.35-1', "architecture": 'amd64'},
    ('games', 'gnome-2048'): {"version": '3.38.2-5+b1', "architecture": 'amd64'},
    ('games', 'gnome-chess'): {"version": '1:48.0-1+b1', "architecture": 'amd64'},
    ('games', 'gnome-klotski'): {"version": '1:3.38.2-4+b1', "architecture": 'amd64'},
    ('games', 'gnome-mahjongg'): {"version": '1:48.1-2+b1', "architecture": 'amd64'},
    ('games', 'gnome-mines'): {"version": '1:48.1-2+b1', "architecture": 'amd64'},
    ('games', 'gnome-nibbles'): {"version": '1:4.2.2-1', "architecture": 'amd64'},
    ('games', 'gnome-robots'): {"version": '1:41.2-2', "architecture": 'amd64'},
    ('games', 'gnome-sudoku'): {"version": '1:48.1-1', "architecture": 'amd64'},
    ('games', 'gnome-taquin'): {"version": '3.38.1-4', "architecture": 'amd64'},
    ('games', 'gnome-tetravex'): {"version": '1:3.38.2-5', "architecture": 'amd64'},
    ('games', 'minetest'): {"version": '5.10.0+dfsg-5+deb13u1', "architecture": 'all'},
    ('games', 'supertuxkart'): {"version": '1.4+dfsg-5+b1', "architecture": 'amd64'},
    ('games', 'wesnoth'): {"version": '1:1.18.5-1', "architecture": 'all'},
    ('internet', 'aria2'): {"version": '1.37.0+debian-3', "architecture": 'amd64'},
    ('internet', 'chromium'): {"version": '154.0.8037.92-1~deb13u1', "architecture": 'amd64'},
    ('internet', 'chromium-l10n'): {"version": '154.0.8037.92-1~deb13u1', "architecture": 'all'},
    ('internet', 'curl'): {"version": '8.14.1-2+deb13u5', "architecture": 'amd64'},
    ('internet', 'evolution'): {"version": '3.56.2-0+deb13u1', "architecture": 'amd64'},
    ('internet', 'filezilla'): {"version": '3.68.1-1', "architecture": 'amd64'},
    ('internet', 'freerdp3-x11'): {"version": '3.15.0+dfsg-2.1+deb13u3', "architecture": 'amd64'},
    ('internet', 'hexchat'): {"version": '2.16.2-1+b6', "architecture": 'amd64'},
    ('internet', 'network-manager-openvpn'): {"version": '1.12.3-1~deb13u1', "architecture": 'amd64'},
    ('internet', 'network-manager-openvpn-gnome'): {"version": '1.12.3-1~deb13u1', "architecture": 'amd64'},
    ('internet', 'nheko'): {"version": '0.12.0+~0.10.0+~1.0.0+~0.3.1-4+b4', "architecture": 'amd64'},
    ('internet', 'openssh-client'): {"version": '1:10.0p1-7+deb13u4', "architecture": 'amd64'},
    ('internet', 'openvpn'): {"version": '2.6.14-1+deb13u3', "architecture": 'amd64'},
    ('internet', 'pidgin'): {"version": '2.14.14-1', "architecture": 'amd64'},
    ('internet', 'qbittorrent'): {"version": '5.1.0-2', "architecture": 'amd64'},
    ('internet', 'remmina'): {"version": '1.4.39+dfsg-1+deb13u1', "architecture": 'amd64'},
    ('internet', 'thunderbird'): {"version": '1:140.17.0esr-1~deb13u1', "architecture": 'amd64'},
    ('internet', 'tigervnc-viewer'): {"version": '1.15.0+dfsg-2.1~deb13u1', "architecture": 'amd64'},
    ('internet', 'transmission-gtk'): {"version": '4.1.0~beta2+dfsg-3+deb13u2', "architecture": 'amd64'},
    ('internet', 'wget'): {"version": '1.25.0-2', "architecture": 'amd64'},
    ('internet', 'wireguard-tools'): {"version": '1.0.20210914-3', "architecture": 'amd64'},
    ('media', 'asunder'): {"version": '3.0.1+ds-1+b1', "architecture": 'amd64'},
    ('media', 'brasero'): {"version": '3.12.3-4', "architecture": 'amd64'},
    ('media', 'cheese'): {"version": '44.1-5', "architecture": 'amd64'},
    ('media', 'clementine'): {"version": '1.4.1+git27-g658f34ec4+dfsg-3', "architecture": 'amd64'},
    ('media', 'guvcview'): {"version": '2.2.1-1', "architecture": 'amd64'},
    ('media', 'handbrake-cli'): {"version": '1.9.2+ds1-1', "architecture": 'amd64'},
    ('media', 'mpv'): {"version": '0.40.0-3+deb13u1', "architecture": 'amd64'},
    ('media', 'parole'): {"version": '4.18.2-1', "architecture": 'amd64'},
    ('media', 'pipewire-audio'): {"version": '1.4.2-1', "architecture": 'all'},
    ('media', 'playerctl'): {"version": '2.4.1-3', "architecture": 'amd64'},
    ('media', 'pulseaudio-utils'): {"version": '17.0+dfsg1-2+b1', "architecture": 'amd64'},
    ('media', 'quodlibet'): {"version": '4.6.0-6', "architecture": 'all'},
    ('media', 'rhythmbox'): {"version": '3.4.8-1+b1', "architecture": 'amd64'},
    ('media', 'sound-juicer'): {"version": '3.40.0-3', "architecture": 'amd64'},
    ('media', 'strawberry'): {"version": '1.2.10-2', "architecture": 'amd64'},
    ('media', 'vlc'): {"version": '3.0.24-0+deb13u1', "architecture": 'amd64'},
    ('media', 'wireplumber'): {"version": '0.5.8-2', "architecture": 'amd64'},
    ('office', 'abiword'): {"version": '3.0.6~dfsg-1', "architecture": 'amd64'},
    ('office', 'gnumeric'): {"version": '1.12.57-1.1+b1', "architecture": 'amd64'},
    ('office', 'hunspell-en-us'): {"version": '1:2020.12.07-4', "architecture": 'all'},
    ('office', 'hyphen-en-us'): {"version": '2.8.8-7', "architecture": 'all'},
    ('office', 'libreoffice-calc'): {"version": '4:25.2.3-2+deb13u8', "architecture": 'amd64'},
    ('office', 'libreoffice-draw'): {"version": '4:25.2.3-2+deb13u8', "architecture": 'amd64'},
    ('office', 'libreoffice-gtk3'): {"version": '4:25.2.3-2+deb13u8', "architecture": 'amd64'},
    ('office', 'libreoffice-help-en-us'): {"version": '4:25.2.3-2+deb13u8', "architecture": 'all'},
    ('office', 'libreoffice-impress'): {"version": '4:25.2.3-2+deb13u8', "architecture": 'amd64'},
    ('office', 'libreoffice-math'): {"version": '4:25.2.3-2+deb13u8', "architecture": 'amd64'},
    ('office', 'libreoffice-writer'): {"version": '4:25.2.3-2+deb13u8', "architecture": 'amd64'},
    ('office', 'mythes-en-us'): {"version": '1:25.2.3-1', "architecture": 'all'},
    ('science', 'gnuplot'): {"version": '6.0.2+dfsg1-1', "architecture": 'all'},
    ('science', 'maxima'): {"version": '5.47.0-7', "architecture": 'amd64'},
    ('science', 'octave'): {"version": '9.4.0-1', "architecture": 'amd64'},
    ('science', 'octave-control'): {"version": '4.1.1-1', "architecture": 'amd64'},
    ('science', 'octave-image'): {"version": '2.16.0-2', "architecture": 'amd64'},
    ('science', 'octave-signal'): {"version": '1.4.6-1', "architecture": 'amd64'},
    ('science', 'python3-matplotlib'): {"version": '3.10.1+dfsg1-4', "architecture": 'amd64'},
    ('science', 'python3-numpy'): {"version": '1:2.2.4+ds-1', "architecture": 'amd64'},
    ('science', 'python3-scipy'): {"version": '1.15.3-1', "architecture": 'amd64'},
    ('science', 'python3-sympy'): {"version": '1.13.3-5', "architecture": 'all'},
    ('science', 'qgis'): {"version": '3.40.6+dfsg-1', "architecture": 'amd64'},
    ('science', 'r-base'): {"version": '4.5.0-3', "architecture": 'all'},
    ('science', 'r-cran-dplyr'): {"version": '1.1.4-4', "architecture": 'amd64'},
    ('science', 'r-cran-ggplot2'): {"version": '3.5.1+dfsg-1', "architecture": 'all'},
    ('science', 'wxmaxima'): {"version": '24.02.1-1+b2', "architecture": 'amd64'},
    ('system', 'apt-file'): {"version": '3.3', "architecture": 'all'},
    ('system', 'baobab'): {"version": '48.0-2+b1', "architecture": 'amd64'},
    ('system', 'bleachbit'): {"version": '4.6.2-2', "architecture": 'all'},
    ('system', 'debfoster'): {"version": '2.8-1', "architecture": 'amd64'},
    ('system', 'deja-dup'): {"version": '45.2-3+b1', "architecture": 'amd64'},
    ('system', 'gdebi'): {"version": '0.9.5.8', "architecture": 'all'},
    ('system', 'gnome-disk-utility'): {"version": '46.1-2+b1', "architecture": 'amd64'},
    ('system', 'gparted'): {"version": '1.6.0-2', "architecture": 'amd64'},
    ('system', 'gufw'): {"version": '24.04.0-3', "architecture": 'all'},
    ('system', 'ncdu'): {"version": '1.22-1', "architecture": 'amd64'},
    ('system', 'synaptic'): {"version": '0.91.7', "architecture": 'amd64'},
    ('system', 'timeshift'): {"version": '24.06.6-2', "architecture": 'amd64'},
    ('system', 'ufw'): {"version": '0.36.2-9', "architecture": 'all'},
}
CORE_BASELINE_NAME = "base-installed-package-identities-001.tsv"
CORE_BASELINE_SHA256 = "c1d3482f8fe4a3533fe832e4d102584fb7cfdae8e3bd0120efe631bed28a456b"
MAX_DPKG_OUTPUT = 4_194_304
PROCESS_GROUP_CLEANUP_WAIT_SECONDS = 1.0
_VERSION_TOKEN = re.compile(r"^[A-Za-z0-9.+:~-]+$")
DPKG_QUERY_ARGV = [
    "/usr/bin/dpkg-query", "-W",
    "-f=${binary:Package}\t${Version}\t${Architecture}\t${db:Status-Abbrev}\n",
]
# Exact 30-pin core baseline derived from the pristine builder baseline
# (base-installed-package-identities-001.tsv, sha256 CORE_BASELINE_SHA256).
CORE_EXPECTED: dict[str, dict[str, str]] = {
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
CORE_BASELINE_COUNT = len(CORE_EXPECTED)


def _unescape_mount_field(value: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), value)


def read_mounts(text: str) -> list[dict[str, str]]:
    mounts = []
    for line in text.splitlines():
        before, separator, after = line.partition(" - ")
        left, right = before.split(), after.split()
        if not separator or len(left) < 5 or not right:
            continue
        mounts.append({
            "mountpoint": _unescape_mount_field(left[4]),
            "filesystem": right[0],
            "source": _unescape_mount_field(right[1]) if len(right) > 1 else "",
        })
    return mounts


def evaluate_install_context(*, marker_is_regular: bool, os_id: str, root_filesystem: str,
                             live_media_mounted: bool, live_boot_arg: bool,
                             uid: int, username: str, machine_id_present: bool,
                             boot_id_present: bool) -> list[str]:
    """Return host preflight failures without performing writes or commands."""
    failures = []
    if not marker_is_regular:
        failures.append("missing required /etc/herizon/installed marker")
    if os_id.lower() != "herizon":
        failures.append("/etc/os-release does not identify Herizon")
    if root_filesystem != "ext4":
        failures.append(f"root filesystem must be ext4; observed {root_filesystem or 'unknown'}")
    if live_media_mounted:
        failures.append(f"live media is mounted at {LIVE_MEDIA_MOUNT}")
    if live_boot_arg:
        failures.append("kernel command line still contains boot=live")
    if uid < 1000 or uid >= 65534 or username in {"herizon", "unknown"}:
        failures.append("run as the installed normal user, not root or the herizon live account")
    if not machine_id_present:
        failures.append("/etc/machine-id is unavailable or empty")
    if not boot_id_present:
        failures.append("current kernel boot ID is unavailable")
    return failures


def command(argv: list[str], *, timeout: int = 90, env: dict[str, str] | None = None) -> dict[str, Any]:
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, env=env, start_new_session=True,
        )
        def signal_group(sig: int) -> None:
            try:
                os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                pass

        def stop_group() -> tuple[str, str]:
            signal_group(signal.SIGTERM)
            try:
                return proc.communicate(timeout=PROCESS_GROUP_CLEANUP_WAIT_SECONDS)
            except subprocess.TimeoutExpired:
                signal_group(getattr(signal, "SIGKILL", 9))
                try:
                    return proc.communicate(timeout=PROCESS_GROUP_CLEANUP_WAIT_SECONDS)
                except subprocess.TimeoutExpired:
                    # Keep the caller bounded even if the OS process API stalls.
                    return "", "process group did not exit after SIGKILL"

        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            stdout, stderr = stop_group()
            timed_out = True
        except BaseException:
            try:
                stop_group()
            except BaseException:
                # Preserve the caller's cancellation/failure while still attempting
                # bounded cleanup of the process group.
                pass
            raise
        return {
            "argv": argv, "exit_code": proc.returncode,
            "stdout": stdout, "stderr": stderr,
            "duration_seconds": round(time.monotonic() - started, 3),
            "timed_out": timed_out,
        }
    except OSError as exc:
        return {
            "argv": argv, "exit_code": None, "stdout": "",
            "stderr": f"{type(exc).__name__}: {exc}",
            "duration_seconds": round(time.monotonic() - started, 3),
            "timed_out": False,
        }


def check(status: str, detail: str, execution: dict[str, Any] | None = None,
          **facts: Any) -> dict[str, Any]:
    result = {"status": status, "detail": detail, **facts}
    if execution is not None:
        result["execution"] = execution
    return result


def _json_object(execution: dict[str, Any]) -> dict[str, Any] | None:
    try:
        value = json.loads(execution["stdout"])
    except (json.JSONDecodeError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _os_id() -> str:
    for line in _read_text(Path("/etc/os-release")).splitlines():
        if line.startswith("ID="):
            return line[3:].strip().strip('"\'')
    return ""


def _current_identity() -> tuple[int, str]:
    uid = os.getuid()
    try:
        return uid, pwd.getpwuid(uid).pw_name
    except KeyError:
        return uid, "unknown"


def _root_mount(mounts: list[dict[str, str]]) -> dict[str, str] | None:
    roots = [item for item in mounts if item["mountpoint"] == "/"]
    return roots[-1] if roots else None


def host_snapshot() -> dict[str, Any]:
    mounts = read_mounts(_read_text(Path("/proc/self/mountinfo")))
    root_mount = _root_mount(mounts)
    uid, username = _current_identity()
    marker_stat = None
    try:
        marker_stat = INSTALLED_MARKER.lstat()
    except OSError:
        pass
    marker_regular = marker_stat is not None and not INSTALLED_MARKER.is_symlink() and stat.S_ISREG(marker_stat.st_mode)
    cmdline = _read_text(Path("/proc/cmdline"))
    live_mounted = any(os.path.normpath(item["mountpoint"]) == LIVE_MEDIA_MOUNT for item in mounts)
    try:
        machine_id = Path("/etc/machine-id").read_text(encoding="ascii").strip()
    except OSError:
        machine_id = ""
    try:
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except OSError:
        boot_id = ""
    failures = evaluate_install_context(
        marker_is_regular=marker_regular, os_id=_os_id(),
        root_filesystem=root_mount["filesystem"] if root_mount else "",
        live_media_mounted=live_mounted,
        live_boot_arg=any(arg == "boot=live" for arg in cmdline.split()),
        uid=uid, username=username, machine_id_present=bool(machine_id),
        boot_id_present=bool(boot_id),
    )
    return {
        "hostname": socket.gethostname(), "machine_id": machine_id or "NOT_CHECKED",
        "boot_id": boot_id or "NOT_CHECKED", "uid": uid, "username": username,
        "os_id": _os_id(), "root_mount": root_mount,
        "installed_marker": {"path": str(INSTALLED_MARKER), "regular_file": marker_regular},
        "live_media_mounted": live_mounted, "kernel_boot_live": "boot=live" in cmdline.split(),
        "preflight": check("FAIL" if failures else "PASS",
                            "; ".join(failures) if failures else "installed ext4 root, no live media, and normal installed user confirmed",
                            failures=failures),
    }


def _safe_output_path(path: Path) -> Path:
    return path.expanduser().absolute()


def _receipt_paths(output: Path | None) -> tuple[Path, Path]:
    target = _safe_output_path(output) if output else (
        Path.home() / ".local/state/herizon/installed-qualification/receipt.json"
    )
    return target, target.with_suffix(".log")


def _read_catalog(path: Path = CATALOG) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if (data.get("schema_version") != 1 or data.get("selection_count") != EXPECTED_SELECTION_COUNT
            or not isinstance(data.get("entries"), list)
            or len(data["entries"]) != EXPECTED_SELECTION_COUNT):
        raise ValueError("installed app catalog is not the expected 226-entry selection")
    names = [item.get("name") for item in data["entries"]]
    if any(not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", name) for name in names):
        raise ValueError("installed app catalog contains an invalid package name")
    if len(set(names)) != EXPECTED_SELECTION_COUNT:
        raise ValueError("installed app catalog package names are not unique")
    core_count = sum(bool(entry.get("core")) for entry in data["entries"])
    if core_count != EXPECTED_CORE_COUNT or EXPECTED_SELECTION_COUNT - core_count != EXPECTED_OPTIONAL_COUNT:
        raise ValueError("installed app catalog does not contain the expected 30 core and 196 optional selections")
    if set(data.get("packs", {})) != {"core", *OPTIONAL_PACKS}:
        raise ValueError("installed app catalog packs differ from the fixed ten-pack allowlist")
    cybersecurity = {entry["name"] for entry in data["entries"] if entry.get("pack") == "cybersecurity"}
    if not {"nmap", "yara", "tshark", "suricata", "bind9-dnsutils"} <= cybersecurity:
        raise ValueError("installed cybersecurity pack is missing a required Debian binary package")
    if {"nikto", "dnsutils"} & cybersecurity:
        raise ValueError("installed cybersecurity pack contains a superseded package name")
    return data


def package_inventory(catalog: dict[str, Any]) -> dict[str, Any]:
    query = command([
        "/usr/bin/dpkg-query", "-W",
        "-f=${binary:Package}\t${Version}\t${db:Status-Abbrev}\n",
    ], timeout=120)
    observed: dict[str, dict[str, str]] = {}
    if query["exit_code"] == 0:
        for line in query["stdout"].splitlines():
            fields = line.split("\t")
            if len(fields) != 3:
                continue
            package = fields[0].split(":", 1)[0]
            observed[package] = {"version": fields[1], "status_abbrev": fields[2]}
    selections = []
    for entry in catalog["entries"]:
        found = observed.get(entry["name"])
        installed = bool(found and found["status_abbrev"][:2] == "ii")
        selections.append({
            "name": entry["name"], "pack": entry["pack"], "core": bool(entry["core"]),
            "state": "INSTALLED" if installed else (
                "CONFIG_FILES_ONLY" if found and found["status_abbrev"].startswith("rc") else "NOT_INSTALLED"
            ),
            "version": found["version"] if found else None,
            "dpkg_status": found["status_abbrev"] if found else None,
        })
    installed_count = sum(item["state"] == "INSTALLED" for item in selections)
    installed_records_valid = all(
        item["state"] != "INSTALLED"
        or (isinstance(item["version"], str) and bool(item["version"].strip())
            and isinstance(item["dpkg_status"], str) and item["dpkg_status"][:2] == "ii")
        for item in selections
    )
    package_query_evidence = {
        "argv": query["argv"], "exit_code": query["exit_code"],
        "stderr": query["stderr"], "duration_seconds": query["duration_seconds"],
        "timed_out": query["timed_out"], "stdout_line_count": len(query["stdout"].splitlines()),
    }
    return {
        "status": "PASS" if (query["exit_code"] == 0 and len(selections) == EXPECTED_SELECTION_COUNT
                               and installed_records_valid) else "FAIL",
        "selection_count": len(selections), "installed_count": installed_count,
        "missing_count": EXPECTED_SELECTION_COUNT - installed_count,
        "installed_records_valid": installed_records_valid,
        "core_count": sum(item["core"] for item in selections),
        "optional_pack_counts": {
            pack: sum(item["pack"] == pack for item in selections)
            for pack in sorted({item["pack"] for item in selections if item["pack"] != "core"})
        },
        "packages": selections, "package_query_evidence": package_query_evidence,
    }


def parse_versions_tsv(text: str, optional_direct: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """Parse the frozen app-pack-versions.tsv table into (pack, package) -> version.

    Mirrors the cache installer's row grammar exactly: the header must be
    ``pack\\tpackage\\tversion``, every row must have exactly three tab fields,
    the pack must be one of the known optional packs (core or unknown packs are
    rejected), the package must be a valid Debian name and the version a valid
    version token, and the resulting key set must equal ``optional_direct``.
    Raises ValueError with a reason substring ("header", "row", "unknown pack",
    "invalid", "duplicate", "differ from catalog").
    """
    if "\r" in text or not text.endswith("\n"):
        raise ValueError("app-pack-versions.tsv must use canonical LF lines")
    lines = text.splitlines()
    if not lines or lines[0] != "pack\tpackage\tversion":
        raise ValueError("app-pack-versions.tsv header mismatch")
    known_packs = set(OPTIONAL_PACKS)
    versions: dict[tuple[str, str], str] = {}
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) != 3:
            raise ValueError("malformed app-pack-versions.tsv row")
        pack, package, version = parts
        key = (pack, package)
        if pack not in known_packs:
            raise ValueError(f"unknown pack {pack!r} in app-pack-versions.tsv")
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", package) or not _VERSION_TOKEN.fullmatch(version):
            raise ValueError("invalid package or version token in app-pack-versions.tsv")
        if key in versions:
            raise ValueError("duplicate app-pack-versions.tsv row")
        versions[key] = version
    if set(versions) != set(optional_direct):
        raise ValueError("version rows differ from catalog")
    return versions


def parse_dpkg_identity(text: str) -> dict[str, dict[str, str]]:
    """Parse 4-column dpkg-query -W output into name -> identity records.

    Each non-blank line must have exactly four tab-separated fields
    (binary package, version, architecture, status). A trailing ``:<arch>``
    suffix on the binary name (Multi-Arch output such as
    ``dconf-gsettings-backend:amd64``) is stripped back to the plain name.
    """
    identity: dict[str, dict[str, str]] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) != 4:
            raise ValueError("malformed dpkg identity line")
        name, version, architecture, status = fields
        base, separator, suffix = name.rpartition(":")
        if separator and suffix == architecture:
            name = base
        if name in identity:
            raise ValueError(f"duplicate or ambiguous normalized dpkg identity for {name!r}")
        identity[name] = {"version": version, "architecture": architecture, "status": status}
    return identity


def app_pack_version_readback(catalog: dict[str, Any], *,
                              versions_path: Path | str | None = None,
                              manifest_pin_source: Path | str | None = None,
                              catalog_sha256: str | None = None,
                              runner: Any = None) -> dict[str, Any]:
    """Read back frozen app-pack versions against the installed dpkg identities.

    The frozen versions table binds the 196 optional selections, CORE_EXPECTED
    binds the 30 pinned core identities, and the manifest pin binds the frozen
    cache's manifest hash.  Absent or malformed inputs fail closed to
    NOT_CHECKED; only a complete, hash-bound, every-row-MATCH readback passes.
    """
    if versions_path is None:
        versions_path = FROZEN_VERSIONS_FILE
    if manifest_pin_source is None:
        manifest_pin_source = FROZEN_MANIFEST_PIN_SOURCE
    if runner is None:
        runner = command
    versions_path = Path(versions_path)
    manifest_pin_source = Path(manifest_pin_source)
    optional_direct = {(entry["pack"], entry["name"]) for entry in catalog["entries"] if not entry.get("core")}
    core_names = {entry["name"] for entry in catalog["entries"] if entry.get("core")}
    pinned_core_count = len(core_names & set(CORE_EXPECTED))
    expected_sources = {"optional": "approved app-pack-versions.tsv (frozen cache)", "core": CORE_BASELINE_NAME}

    def not_checked(detail: str, *, rows: list[dict[str, Any]], row_count: int, total: int,
                    complete_226: bool, tsv_hash: str | None, catalog_hash: str | None,
                    manifest_hash: str | None, manifest_present: bool,
                    dpkg_exit: int | None = None, dpkg_timed_out: bool = False,
                    dpkg_duration: float = 0, dpkg_lines: int = 0) -> dict[str, Any]:
        return {
            "status": "NOT_CHECKED", "detail": detail, "rows": rows,
            "counts": {"optional_expected": EXPECTED_OPTIONAL_COUNT, "core_pinned": pinned_core_count,
                       "row_count": row_count, "total": total, "complete_226": complete_226},
            "hash_binding": {
                "catalog_sha256": catalog_hash, "tsv_sha256": tsv_hash, "manifest_sha256": manifest_hash,
                "core_baseline_sha256": CORE_BASELINE_SHA256, "core_baseline_name": CORE_BASELINE_NAME,
                "core_baseline_count": CORE_BASELINE_COUNT, "pinned_core_count": pinned_core_count,
                "row_count": row_count, "manifest_pin_source_present": manifest_present,
            },
            "dpkg_query": {"argv": DPKG_QUERY_ARGV, "exit_code": dpkg_exit, "timed_out": dpkg_timed_out,
                           "duration_seconds": dpkg_duration, "stdout_line_count": dpkg_lines},
            "expected_sources": expected_sources,
        }

    if len(optional_direct) != EXPECTED_OPTIONAL_COUNT:
        return not_checked("catalog does not match the 196-entry optional set", rows=[],
                           row_count=0, total=0, complete_226=False, tsv_hash=None,
                           catalog_hash=None, manifest_hash=None, manifest_present=False)
    try:
        raw = versions_path.read_bytes()
    except OSError:
        return not_checked(
            f"no frozen versions table at {versions_path}; this image was not built from the frozen app-pack cache",
            rows=[], row_count=0, total=0, complete_226=False, tsv_hash=None,
            catalog_hash=None, manifest_hash=None, manifest_present=False,
        )
    tsv_sha256 = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return not_checked(f"{versions_path} is not UTF-8; frozen versions table is unusable",
                           rows=[], row_count=0, total=0, complete_226=False, tsv_hash=tsv_sha256,
                           catalog_hash=None, manifest_hash=None, manifest_present=False)
    if "\r" in text or not text.endswith("\n"):
        return not_checked(f"{versions_path} must use canonical LF lines; frozen versions table is unusable",
                           rows=[], row_count=0, total=0, complete_226=False, tsv_hash=tsv_sha256,
                           catalog_hash=None, manifest_hash=None, manifest_present=False)
    try:
        versions = parse_versions_tsv(text, optional_direct)
    except ValueError as exc:
        return not_checked(f"{versions_path}: {exc}", rows=[], row_count=0, total=0,
                           complete_226=False, tsv_hash=tsv_sha256,
                           catalog_hash=None, manifest_hash=None, manifest_present=False)
    if catalog_sha256 is None:
        try:
            catalog_sha256 = hashlib.sha256(Path(CATALOG).read_bytes()).hexdigest()
        except OSError:
            return not_checked(f"catalog at {CATALOG} could not be read for hash binding",
                               rows=[], row_count=0, total=0, complete_226=False, tsv_hash=tsv_sha256,
                               catalog_hash=None, manifest_hash=None, manifest_present=False)
    manifest_sha256 = None
    manifest_present = False
    try:
        manifest_data = json.loads(manifest_pin_source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        manifest_data = None
    if isinstance(manifest_data, dict):
        cache_pin = manifest_data.get("frozen_app_pack_cache")
        if isinstance(cache_pin, dict):
            value = cache_pin.get("manifest_sha256")
            if isinstance(value, str) and value:
                manifest_sha256 = value
                manifest_present = True

    try:
        catalog_bytes = Path(CATALOG).read_bytes()
        actual_catalog_sha256 = hashlib.sha256(catalog_bytes).hexdigest()
        disk_catalog = json.loads(catalog_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return not_checked("approved catalog bytes could not be verified", rows=[], row_count=0,
                           total=0, complete_226=False, tsv_hash=tsv_sha256,
                           catalog_hash=None, manifest_hash=manifest_sha256, manifest_present=manifest_present)
    if (actual_catalog_sha256 != FROZEN_CATALOG_SHA256 or disk_catalog != catalog
            or (catalog_sha256 is not None and catalog_sha256 != actual_catalog_sha256)):
        return not_checked("catalog does not match the approved hash-pinned selection", rows=[], row_count=0,
                           total=0, complete_226=False, tsv_hash=tsv_sha256,
                           catalog_hash=actual_catalog_sha256, manifest_hash=manifest_sha256,
                           manifest_present=manifest_present)
    catalog_sha256 = actual_catalog_sha256
    if tsv_sha256 != FROZEN_VERSIONS_SHA256:
        return not_checked("frozen versions table digest differs from the approved signed manifest selection",
                           rows=[], row_count=0, total=0, complete_226=False, tsv_hash=tsv_sha256,
                           catalog_hash=catalog_sha256, manifest_hash=manifest_sha256,
                           manifest_present=manifest_present)
    if manifest_sha256 != FROZEN_MANIFEST_SHA256:
        return not_checked("source-inputs does not pin the approved frozen app-pack manifest",
                           rows=[], row_count=0, total=0, complete_226=False, tsv_hash=tsv_sha256,
                           catalog_hash=catalog_sha256, manifest_hash=manifest_sha256,
                           manifest_present=manifest_present)
    if set(optional_direct) != set(FROZEN_OPTIONAL_EXPECTED):
        return not_checked("catalog optional selection differs from the approved signed manifest rows",
                           rows=[], row_count=0, total=0, complete_226=False, tsv_hash=tsv_sha256,
                           catalog_hash=catalog_sha256, manifest_hash=manifest_sha256,
                           manifest_present=manifest_present)
    if versions != {key: row["version"] for key, row in FROZEN_OPTIONAL_EXPECTED.items()}:
        return not_checked("TSV version rows differ from the approved signed manifest rows",
                           rows=[], row_count=0, total=0, complete_226=False, tsv_hash=tsv_sha256,
                           catalog_hash=catalog_sha256, manifest_hash=manifest_sha256,
                           manifest_present=manifest_present)

    execution = runner(DPKG_QUERY_ARGV, timeout=120)
    identity: dict[str, dict[str, str]] = {}
    window_failed = (execution.get("exit_code") != 0 or execution.get("timed_out")
                     or len(execution.get("stdout") or "") > MAX_DPKG_OUTPUT)
    if not window_failed:
        try:
            identity = parse_dpkg_identity(execution.get("stdout") or "")
        except ValueError:
            window_failed = True

    rows: list[dict[str, Any]] = []
    for entry in catalog["entries"]:
        name = entry["name"]
        core = bool(entry.get("core"))
        pack = entry["pack"]
        if core:
            pin = CORE_EXPECTED.get(name)
            expected = pin["version"] if pin is not None else None
            expected_architecture = pin["architecture"] if pin is not None else None
        else:
            expected = versions.get((pack, name))
            expected_architecture = FROZEN_OPTIONAL_EXPECTED[(pack, name)]["architecture"]
        found = identity.get(name)
        installed = None
        architecture = None
        if found is not None and found["status"][:2] == "ii":
            installed = found["version"]
            architecture = found["architecture"]
        if expected is None:
            match = "NOT_CHECKED"
            detail = "core selection is not covered by the pinned core baseline"
        elif installed is None:
            match = "NOT_CHECKED"
            detail = "package is not installed in the ii state (or dpkg output was unreadable)"
        elif expected_architecture is not None and architecture != expected_architecture:
            match = "MISMATCH"
            detail = f"installed architecture {architecture!r} differs from the pinned {expected_architecture!r}"
        elif installed == expected:
            match = "MATCH"
            detail = ""
        else:
            match = "MISMATCH"
            detail = ""
        rows.append({
            "name": name, "pack": pack, "core": core,
            "expected": expected, "installed": installed, "architecture": architecture,
            "match": match, "detail": detail, "expected_architecture": expected_architecture,
        })

    row_count = sum(1 for row in rows if row["expected"] is not None)
    optional_bound = sum(1 for row in rows if not row["core"] and row["expected"] is not None)
    complete_226 = pinned_core_count == EXPECTED_CORE_COUNT and optional_bound == EXPECTED_OPTIONAL_COUNT
    total = EXPECTED_SELECTION_COUNT if complete_226 else row_count
    counts = {"optional_expected": EXPECTED_OPTIONAL_COUNT, "core_pinned": pinned_core_count,
              "row_count": row_count, "total": total, "complete_226": complete_226}
    dpkg_query = {
        "argv": DPKG_QUERY_ARGV, "exit_code": execution.get("exit_code"),
        "timed_out": execution.get("timed_out", False),
        "duration_seconds": execution.get("duration_seconds", 0),
        "stdout_line_count": len((execution.get("stdout") or "").splitlines()),
    }
    mismatched = [row for row in rows if row["match"] == "MISMATCH"]
    if mismatched:
        status = "FAIL"
        detail = f"{len(mismatched)} installed package version(s) disagree with the frozen app-pack version pins"
    elif window_failed:
        status = "NOT_CHECKED"
        detail = "dpkg identity query failed, timed out, or produced unusable output; installed versions were not read"
    elif not complete_226:
        status = "NOT_CHECKED"
        detail = "not all 30 core pins and 196 optional frozen versions are bound; complete 226-selection readback not established"
    elif any(row["match"] != "MATCH" for row in rows):
        status = "NOT_CHECKED"
        detail = "one or more selections could not be matched to the installed dpkg identities"
    elif not (catalog_sha256 and tsv_sha256 and manifest_sha256 and CORE_BASELINE_SHA256):
        status = "NOT_CHECKED"
        detail = "hash binding is incomplete (catalog, frozen TSV, manifest pin, or core baseline not all bound)"
    else:
        status = "PASS"
        detail = "all 226 installed selections match the frozen app-pack versions and the 30-pin core baseline"
    return {
        "status": status, "detail": detail, "rows": rows, "counts": counts,
        "hash_binding": {
            "catalog_sha256": catalog_sha256, "tsv_sha256": tsv_sha256,
            "manifest_sha256": manifest_sha256, "core_baseline_sha256": CORE_BASELINE_SHA256,
            "core_baseline_name": CORE_BASELINE_NAME, "core_baseline_count": CORE_BASELINE_COUNT,
            "pinned_core_count": pinned_core_count, "row_count": row_count,
            "manifest_pin_source_present": manifest_present,
        },
        "dpkg_query": dpkg_query, "expected_sources": expected_sources,
    }


def default_assistance_state(uid: int, client_factory=None) -> dict[str, Any]:
    """Read current per-user service choices without starting, pausing, or owning inference."""
    current_uid = os.getuid() if hasattr(os, "getuid") else uid
    if type(uid) is not int or uid != current_uid:
        return check("NOT_CHECKED", "assistance status is read only for the current user")
    runtime_value = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime_value:
        return check("NOT_CHECKED", "XDG_RUNTIME_DIR is unavailable; the probe will not start the user service")
    runtime = Path(runtime_value)
    if not runtime_value.startswith("/") or ".." in runtime_value.split("/"):
        return check("NOT_CHECKED", "XDG_RUNTIME_DIR is not an absolute session path")
    try:
        from li.assistance_session import expected_session_token_from_env

        expected_session_token = expected_session_token_from_env(os.environ)
        if expected_session_token == "0" * 64:
            return check("NOT_CHECKED", "graphical session identity is unavailable; no service was started")
        if hasattr(os, "getuid") and runtime != Path(f"/run/user/{os.getuid()}"):
            return check("NOT_CHECKED", "XDG_RUNTIME_DIR does not belong to the current user session")
        if client_factory is None:
            from li.os_assistance_client import AssistanceClient
            client_factory = AssistanceClient
        client = client_factory(runtime / "herizon", expected_session_token=expected_session_token)
        response = client.request("status", {}, {"client": "bubble", "root_ids": [], "shell": "none"}, timeout=2)
        payload = response.get("payload") if isinstance(response, dict) else None
        fields = ("core_enabled", "privacy_paused", "chat_show")
        if not isinstance(response, dict) or response.get("state") != "complete" or not isinstance(payload, dict) or any(
                type(payload.get(name)) is not bool for name in fields):
            return check("NOT_CHECKED", "the existing user service did not return valid preference status",
                         response_state=response.get("state") if isinstance(response, dict) else None)
        active = payload["core_enabled"] and not payload["privacy_paused"]
        status = "PASS" if active and payload.get("settings_state") == "available" else "NOT_CHECKED"
        detail = ("existing core is active; current chat visibility is recorded independently"
                  if status == "PASS" else "current user choice is preserved; active core availability is not established")
        return check(status, detail,
                     core_enabled=payload["core_enabled"], privacy_paused=payload["privacy_paused"],
                     chat_show=payload["chat_show"], settings_state=payload.get("settings_state"),
                     model_loaded=payload.get("model_loaded"), service_state="observed",
                     default_policy="new installs default core/chat on; explicit existing choices are preserved")
    except Exception as exc:
        return check("NOT_CHECKED", f"existing user service status was unavailable ({type(exc).__name__}); no service was started")


def authentication_configuration(username: str) -> dict[str, Any]:
    sudoers_root = Path("/etc/sudoers.d")
    user_rule = False
    group_rule = False
    user_nopasswd_rule = False
    paths = [Path("/etc/sudoers")]
    if sudoers_root.is_dir():
        paths.extend(sudoers_root.iterdir())
    for path in paths:
        if path.is_file() and not path.is_symlink():
            contents = _read_text(path)
            user_rule = user_rule or bool(re.search(rf"(?m)^\s*{re.escape(username)}\s+", contents))
            group_rule = group_rule or bool(re.search(r"(?m)^\s*%sudo\s+", contents))
            user_nopasswd_rule = user_nopasswd_rule or bool(re.search(
                rf"(?m)^\s*{re.escape(username)}\s+[^\n]*\bNOPASSWD:", contents
            ))
    groups = []
    try:
        account = pwd.getpwnam(username)
        groups = [group.gr_name for group in __import__("grp").getgrall()
                  if username in group.gr_mem or group.gr_gid == account.pw_gid]
    except KeyError:
        pass
    policy = Path("/usr/share/polkit-1/actions/org.jehorizon.herizon.pack.policy")
    policy_auth_admin = "<allow_active>auth_admin</allow_active>" in _read_text(policy)
    return {
        "sudoers_user_rule_configured": user_rule, "sudo_group_rule_configured": group_rule,
        "sudoers_nopasswd_rule_configured": user_nopasswd_rule,
        "configured_mode": "NOPASSWD rule present" if user_nopasswd_rule else (
            "sudo rule present; actual authentication mode NOT_CHECKED" if user_rule or group_rule
            else "no matching rule observed; actual authentication mode NOT_CHECKED"
        ),
        "user_in_sudo_group": "sudo" in groups,
        "pack_polkit_auth_admin_configured": policy_auth_admin,
        "actual_password_or_authentication_ui": "NOT_CHECKED",
    }


def cli_status() -> dict[str, Any]:
    state_dir = Path(tempfile.mkdtemp(prefix="herizon-installed-status-"))
    status_run = command([CLI, "--json", "--state", str(state_dir), "status"])
    data = _json_object(status_run)
    version = data.get("version") if data else None
    passed = status_run["exit_code"] == 0 and isinstance(version, str) and bool(version)
    shutil.rmtree(state_dir, ignore_errors=True)
    return check("PASS" if passed else "FAIL", "real installed CLI status and runtime version",
                 status_run, runtime_version=version,
                 trained_model_count=(data or {}).get("heads", {}).get("trained_models_loaded"))


def cli_selftest() -> dict[str, Any]:
    test_env = dict(os.environ)
    test_env.pop("HERIZON_STATE", None)
    test_run = command([CLI, "--json", "test"], timeout=180, env=test_env)
    data = _json_object(test_run)
    names = {item.get("name") for item in (data or {}).get("checks", [])}
    required_names = {
        "grounded local retrieval", "broker receipt and observation",
        "unknown intent refusal", "root traversal refusal", "changed plan target refusal",
        "measured system inspection",
    }
    passed = test_run["exit_code"] == 0 and data is not None and data.get("state") == "PASS" and required_names <= names
    return check(
        "PASS" if passed else "FAIL",
        "installed herizon --json test exercised retrieval, broker reads, and refusals",
        test_run, checks=data.get("checks", []) if data else [],
        required_checks=sorted(required_names), missing_checks=sorted(required_names - names),
    )


def _tool_available(name: str) -> str | None:
    return shutil.which(name)


def _feature_command(argv: list[str], *, expected_code: int = 0, contains: str | None = None,
                     timeout: int = 120) -> dict[str, Any]:
    result = command(argv, timeout=timeout)
    passed = result["exit_code"] == expected_code and not result["timed_out"]
    if contains is not None:
        passed = passed and contains in result["stdout"]
    return check("PASS" if passed else "FAIL", "actual local feature command", result,
                 expected_exit_code=expected_code)


def _ipv4_checksum(header: bytes) -> int:
    if len(header) % 2:
        header += b"\x00"
    total = sum(struct.unpack(f"!{len(header) // 2}H", header))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


def _pcap_ipv4_checksum_valid(path: Path) -> bool:
    try:
        packet = path.read_bytes()
    except OSError:
        return False
    frame_offset = 24 + 16
    ip_offset = frame_offset + 14
    if len(packet) < ip_offset + 20 or packet[frame_offset + 12:frame_offset + 14] != b"\x08\x00":
        return False
    first = packet[ip_offset]
    header_length = (first & 0x0F) * 4
    if first >> 4 != 4 or header_length < 20 or len(packet) < ip_offset + header_length:
        return False
    header = packet[ip_offset:ip_offset + header_length]
    return _ipv4_checksum(header) == 0


def _pcap_udp(path: Path, payload: bytes = b"HERIZON_LOCAL_PCAP_FIXTURE") -> None:
    source_ip, destination_ip = bytes((192, 0, 2, 10)), bytes((198, 51, 100, 20))
    udp = struct.pack("!HHHH", 45000, 53, 8 + len(payload), 0) + payload
    ip_total = 20 + len(udp)
    ip_header = struct.pack("!BBHHHBBH4s4s", 0x45, 0, ip_total, 1, 0, 64, 17, 0, source_ip, destination_ip)
    ip_header = struct.pack(
        "!BBHHHBBH4s4s", 0x45, 0, ip_total, 1, 0, 64, 17,
        _ipv4_checksum(ip_header), source_ip, destination_ip,
    )
    ethernet = bytes.fromhex("00112233445566778899aabb0800") + ip_header + udp
    with path.open("wb") as stream:
        stream.write(struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        stream.write(struct.pack("<IIII", 1700000000, 123456, len(ethernet), len(ethernet)))
        stream.write(ethernet)


def _eve_events(path: Path) -> list[dict[str, Any]] | None:
    if path.is_symlink() or not path.is_file():
        return None
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    lines = [line for line in lines if line.strip()]
    if not lines:
        return None
    events = []
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(event, dict):
            return None
        events.append(event)
    return events


def _eve_has_sid(events: list[dict[str, Any]] | None, sid: int) -> bool:
    for event in events or []:
        alert = event.get("alert")
        if (event.get("event_type") == "alert" and isinstance(alert, dict)
                and alert.get("signature_id") == sid):
            return True
    return False


def _eve_udp_packets(events: list[dict[str, Any]] | None) -> int | None:
    packet_counts = []
    for event in events or []:
        stats = event.get("stats")
        decoder = stats.get("decoder") if isinstance(stats, dict) else None
        count = decoder.get("udp") if isinstance(decoder, dict) else None
        if isinstance(count, int) and not isinstance(count, bool):
            packet_counts.append(count)
    return max(packet_counts) if packet_counts else None


def _suricata_checks(suricata: str | None, config: Path, root: Path, *, runner=None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Check local engine behavior without depending on or fetching a production rules feed."""
    if runner is None:
        runner = command

    try:
        production_rules_present = SURICATA_RULES_PATH.is_file()
    except OSError as exc:
        ruleset = check(
            "NOT_CHECKED", "production rules-file presence could not be observed with the current user's permissions",
            path=str(SURICATA_RULES_PATH), present=None, observation_error=type(exc).__name__,
        )
    else:
        if production_rules_present:
            ruleset = check(
                "NOT_CHECKED", "a production rules file exists; its provenance, validity, and freshness were not checked",
                path=str(SURICATA_RULES_PATH), present=True,
            )
        else:
            ruleset = check(
                "NOT_READY", "no production Suricata rules file is installed; no feed was fetched",
                path=str(SURICATA_RULES_PATH), present=False,
            )

    if not suricata:
        return check("NOT_CHECKED", "Suricata executable is not installed; cybersecurity pack may be absent"), ruleset
    if not config.is_file():
        return check("FAIL", "Suricata is installed but its system configuration is missing"), ruleset

    fixture_root = root / "suricata-local-fixtures"
    fixture_root.mkdir(parents=True, exist_ok=True)
    valid_rule = fixture_root / "herizon-local.rules"
    valid_rule.write_text(
        'alert udp 192.0.2.10 45000 -> 198.51.100.20 53 '
        '(msg:"HERIZON_LOCAL_SURICATA_FIXTURE"; content:"HERIZON_LOCAL_PCAP_FIXTURE"; '
        f"sid:{SURICATA_LOCAL_TEST_SID}; rev:1;)\n",
        encoding="utf-8",
    )
    invalid_rule = fixture_root / "intentionally-invalid.rules"
    invalid_rule.write_text("INTENTIONALLY_INVALID_RULE_FIXTURE\n", encoding="utf-8")
    positive_pcap = fixture_root / "suricata-positive.pcap"
    negative_pcap = fixture_root / "suricata-negative.pcap"
    _pcap_udp(positive_pcap)
    _pcap_udp(negative_pcap, payload=b"HERIZON_LOCAL_SAFE_FIXTURE")

    def invoke(arguments: list[str], name: str) -> dict[str, Any]:
        logs = fixture_root / name
        logs.mkdir(parents=True, exist_ok=True)
        cache = fixture_root / "hyperscan-cache"
        cache.mkdir(parents=True, exist_ok=True)
        return runner(
            arguments + [
                "--set", "unix-command.enabled=no",
                "--set", f"detect.sgh-mpm-caching-path={cache}",
                "-l", str(logs),
            ],
            timeout=180,
        )

    base = [suricata, "-c", str(config)]
    valid_validation = invoke(
        base + ["-T", "--init-errors-fatal", "-S", str(valid_rule)], "valid-rule-validation",
    )
    invalid_validation = invoke(
        base + ["-T", "--init-errors-fatal", "-S", str(invalid_rule)], "invalid-rule-validation",
    )
    positive_replay = invoke(
        base + ["--init-errors-fatal", "-S", str(valid_rule), "-r", str(positive_pcap)], "positive-pcap-replay",
    )
    negative_replay = invoke(
        base + ["--init-errors-fatal", "-S", str(valid_rule), "-r", str(negative_pcap)], "negative-pcap-replay",
    )

    positive_events = _eve_events(fixture_root / "positive-pcap-replay" / "eve.json")
    negative_events = _eve_events(fixture_root / "negative-pcap-replay" / "eve.json")
    positive_udp_packets = _eve_udp_packets(positive_events)
    negative_udp_packets = _eve_udp_packets(negative_events)
    positive_sid_seen = _eve_has_sid(positive_events, SURICATA_LOCAL_TEST_SID)
    negative_sid_absent = (negative_events is not None
                           and not _eve_has_sid(negative_events, SURICATA_LOCAL_TEST_SID))
    controls = {
        "valid_rule_accepted": valid_validation["exit_code"] == 0 and not valid_validation["timed_out"],
        "invalid_rule_rejected": invalid_validation["exit_code"] not in (None, 0) and not invalid_validation["timed_out"],
        "positive_fixture_ipv4_checksum_valid": _pcap_ipv4_checksum_valid(positive_pcap),
        "negative_fixture_ipv4_checksum_valid": _pcap_ipv4_checksum_valid(negative_pcap),
        "positive_replay_succeeded": positive_replay["exit_code"] == 0 and not positive_replay["timed_out"],
        "positive_eve_log_valid": positive_events is not None,
        "positive_udp_packet_processed": positive_udp_packets is not None and positive_udp_packets >= 1,
        "positive_expected_sid_seen": positive_sid_seen,
        "negative_replay_succeeded": negative_replay["exit_code"] == 0 and not negative_replay["timed_out"],
        "negative_eve_log_valid": negative_events is not None,
        "negative_udp_packet_processed": negative_udp_packets is not None and negative_udp_packets >= 1,
        "negative_expected_sid_absent": negative_sid_absent,
    }
    passed = all(controls.values())
    return check(
        "PASS" if passed else "FAIL",
        "Suricata local rules and offline PCAP behavior; production ruleset readiness is reported separately",
        controls=controls, positive_expected_sid=SURICATA_LOCAL_TEST_SID,
        positive_execution=positive_replay, negative_execution=negative_replay,
        valid_rule_validation=valid_validation, invalid_rule_validation=invalid_validation,
        positive_expected_sid_seen=positive_sid_seen, negative_expected_sid_absent=negative_sid_absent,
        positive_udp_packets=positive_udp_packets, negative_udp_packets=negative_udp_packets,
        ruleset_status_separate=True,
    ), ruleset


def feature_checks() -> tuple[dict[str, Any], dict[str, Any]]:
    results: dict[str, Any] = {}
    suricata_ruleset: dict[str, Any] = check(
        "NOT_CHECKED", "Suricata feature checks did not run",
    )
    with tempfile.TemporaryDirectory(prefix="herizon-installed-features-") as temporary:
        root = Path(temporary)
        text_file = root / "canary.txt"
        text_file.write_text("HERIZON_LOCAL_FEATURE_CANARY\n", encoding="utf-8")
        rule_file = root / "canary.yar"
        rule_file.write_text(
            'rule herizon_local_canary { strings: $marker = "HERIZON_LOCAL_FEATURE_CANARY" condition: $marker }\n',
            encoding="utf-8",
        )

        yara = _tool_available("yara")
        if not yara:
            results["yara"] = check("NOT_CHECKED", "YARA executable is not installed; cybersecurity pack may be absent")
        else:
            positive = command([yara, str(rule_file), str(text_file)])
            text_file.write_text("HERIZON_LOCAL_SAFE_FIXTURE\n", encoding="utf-8")
            negative = command([yara, str(rule_file), str(text_file)])
            passed = (positive["exit_code"] == 0 and "herizon_local_canary" in positive["stdout"]
                      and negative["exit_code"] in (0, 1) and not negative["stdout"].strip())
            results["yara"] = check(
                "PASS" if passed else "FAIL", "YARA matched positive local fixture and rejected safe local fixture",
                positive=positive, negative=negative,
            )

        nmap = _tool_available("nmap")
        if not nmap:
            results["nmap"] = check("NOT_CHECKED", "Nmap executable is not installed; cybersecurity pack may be absent")
        else:
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                port = listener.getsockname()[1]
                scan = command([nmap, "-n", "-Pn", "-sT", "--open", "--reason", "-p", str(port), "127.0.0.1"], timeout=60)
                passed = scan["exit_code"] == 0 and re.search(rf"\b{port}/tcp\s+open\b", scan["stdout"]) is not None
                results["nmap"] = check("PASS" if passed else "FAIL",
                                        "Nmap scanned only one locally opened loopback TCP port",
                                        scan, target="127.0.0.1", port=port)
            finally:
                listener.close()

        tshark = _tool_available("tshark")
        if not tshark:
            results["tshark"] = check("NOT_CHECKED", "tshark executable is not installed; cybersecurity pack may be absent")
        else:
            pcap = root / "local-fixture.pcap"
            _pcap_udp(pcap)
            capture = command([
                tshark, "-n", "-r", str(pcap), "-T", "fields", "-e", "frame.number",
                "-e", "ip.src", "-e", "ip.dst", "-e", "udp.srcport", "-e", "udp.dstport",
            ], timeout=60)
            passed = (capture["exit_code"] == 0 and "192.0.2.10" in capture["stdout"]
                      and "198.51.100.20" in capture["stdout"] and "45000" in capture["stdout"]
                      and "53" in capture["stdout"])
            results["tshark"] = check("PASS" if passed else "FAIL",
                                      "tshark decoded only the generated local PCAP fixture", capture,
                                      input=str(pcap))

        suricata = _tool_available("suricata")
        results["suricata"], suricata_ruleset = _suricata_checks(
            suricata, Path("/etc/suricata/suricata.yaml"), root,
        )

        rg = _tool_available("rg")
        find = _tool_available("find")
        jq = _tool_available("jq")
        dev_dir = root / "development"
        dev_dir.mkdir()
        fixture = dev_dir / "hello.c"
        fixture.write_text('#include <stdio.h>\nint main(void) { puts("HERIZON_LOCAL_BUILD_OK"); return 0; }\n', encoding="utf-8")
        matches: dict[str, Any] = {}
        if rg:
            matches["ripgrep"] = _feature_command([rg, "-n", "HERIZON_LOCAL_BUILD_OK", str(fixture)], contains="HERIZON_LOCAL_BUILD_OK")
        else:
            matches["ripgrep"] = check("NOT_CHECKED", "ripgrep executable is not installed")
        if find:
            matches["find"] = _feature_command([find, str(dev_dir), "-maxdepth", "1", "-name", "hello.c", "-print"], contains=str(fixture))
        else:
            matches["find"] = check("NOT_CHECKED", "find executable is not installed")
        if jq:
            json_file = root / "local.json"
            json_file.write_text('{"qualification":"local","ok":true}\n', encoding="utf-8")
            matches["jq"] = _feature_command([jq, "-e", ".ok == true", str(json_file)], contains="true")
        else:
            matches["jq"] = check("NOT_CHECKED", "jq executable is not installed")
        git = _tool_available("git")
        compiler = _tool_available("cc") or _tool_available("gcc")
        if not git:
            matches["git_build"] = check("NOT_CHECKED", "git executable is not installed")
        elif not compiler:
            matches["git_build"] = check("NOT_CHECKED", "C compiler is not installed")
        else:
            initialized = command([git, "init", "--quiet", str(dev_dir)])
            added = command([git, "-C", str(dev_dir), "-c", "user.name=Herizon Qualification",
                             "-c", "user.email=qualification@localhost", "add", "hello.c"])
            committed = command([git, "-C", str(dev_dir), "-c", "user.name=Herizon Qualification",
                                 "-c", "user.email=qualification@localhost", "commit", "--quiet", "-m", "local fixture"])
            built_path = dev_dir / "hello"
            built = command([compiler, "-Wall", "-Werror", str(fixture), "-o", str(built_path)], timeout=90)
            executed = command([str(built_path)]) if built["exit_code"] == 0 else {
                "argv": [str(built_path)], "exit_code": None, "stdout": "", "stderr": "build failed",
                "duration_seconds": 0, "timed_out": False,
            }
            inspected = command([git, "-C", str(dev_dir), "show", "HEAD:hello.c"])
            passed = all(x["exit_code"] == 0 for x in (initialized, added, committed, built, executed, inspected))
            passed = passed and "HERIZON_LOCAL_BUILD_OK" in executed["stdout"] and "HERIZON_LOCAL_BUILD_OK" in inspected["stdout"]
            matches["git_build"] = check(
                "PASS" if passed else "FAIL", "local git commit, C build, and executable ran inside a temporary directory",
                git_init=initialized, git_add=added, git_commit=committed, compile=built,
                execute=executed, committed_source=inspected,
            )
        results["development"] = matches
    return results, suricata_ruleset


def _status_leaves(value: Any, prefix: str) -> list[tuple[str, str]]:
    """Return every explicitly reported check status below a receipt section."""
    leaves: list[tuple[str, str]] = []
    if isinstance(value, dict):
        status = value.get("status")
        if isinstance(status, str):
            leaves.append((prefix, status))
        for key, child in value.items():
            if key != "status" and isinstance(child, (dict, list)):
                leaves.extend(_status_leaves(child, f"{prefix}.{key}"))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            if isinstance(child, (dict, list)):
                leaves.extend(_status_leaves(child, f"{prefix}[{index}]"))
    return leaves


def _all_selections_installed(inventory: Any) -> bool:
    if not isinstance(inventory, dict) or inventory.get("status") != "PASS":
        return False
    selections = inventory.get("packages")
    if not isinstance(selections, list) or len(selections) != EXPECTED_SELECTION_COUNT:
        return False
    names: set[str] = set()
    for item in selections:
        if not isinstance(item, dict):
            return False
        name = item.get("name")
        status = item.get("dpkg_status")
        version = item.get("version")
        if (not isinstance(name, str) or not name or name in names
                or item.get("state") != "INSTALLED"
                or not isinstance(version, str) or not version.strip()
                or not isinstance(status, str) or status[:2] != "ii"):
            return False
        names.add(name)
    return len(names) == EXPECTED_SELECTION_COUNT


def aggregate_receipt_status(
    required: dict[str, Any], optional: dict[str, Any], *,
    install_packs: bool, include_ai: bool, persistence_requested: bool,
) -> dict[str, Any]:
    """Apply required and explicitly requested opt-in checks to the receipt."""
    required_failures = [
        name for name, result in required.items()
        if not isinstance(result, dict) or result.get("status") != "PASS"
    ]
    required_not_checked = [
        name for name, result in required.items()
        if isinstance(result, dict) and result.get("status") == "NOT_CHECKED"
    ]
    opt_in_failures: list[str] = []
    if install_packs:
        for name in ("pack_installation", "package_inventory_after_packs", "all_226_selections_installed"):
            result = optional.get(name)
            if not isinstance(result, dict) or result.get("status") != "PASS":
                opt_in_failures.append(name)
        inventory = optional.get("package_inventory_after_packs")
        if not _all_selections_installed(inventory):
            if "all_226_selections_installed" not in opt_in_failures:
                opt_in_failures.append("all_226_selections_installed")
        features = optional.get("installed_tool_features")
        required_feature_paths = (
            "yara", "nmap", "tshark", "suricata",
            "development.ripgrep", "development.find", "development.jq", "development.git_build",
        )
        for path in required_feature_paths:
            result = features
            for component in path.split("."):
                result = result.get(component) if isinstance(result, dict) else None
            if not isinstance(result, dict) or result.get("status") != "PASS":
                opt_in_failures.append(f"installed_tool_features.{path}")
        # Production-rule readiness is reported separately from local engine
        # feature qualification. Only the explicit readiness states are valid;
        # a synthetic PASS or any missing/unknown/FAIL status is rejected.
        production_ruleset = optional.get("suricata_ruleset")
        if (not isinstance(production_ruleset, dict)
                or production_ruleset.get("status") not in {"NOT_READY", "NOT_CHECKED"}):
            opt_in_failures.append("suricata_ruleset")
    if include_ai:
        result = optional.get("installed_assistance_acceptance")
        if not isinstance(result, dict) or result.get("status") != "PASS":
            opt_in_failures.append("installed_assistance_acceptance")
    if persistence_requested:
        result = optional.get("persistence")
        if not isinstance(result, dict) or result.get("status") != "PASS":
            opt_in_failures.append("persistence")
    return {
        "status": "FAIL" if required_failures or opt_in_failures else "PASS",
        "required_failures": required_failures,
        "required_not_checked": required_not_checked,
        "opt_in_failures": opt_in_failures,
    }


def _pack_cache_snapshot(pack: str) -> dict[str, Any]:
    root = Path("/var/cache/herizon/app-packs") / pack
    archives = sorted(root.glob("*.deb")) if root.is_dir() else []
    return {"directory": str(root), "archive_count": len(archives),
            "bytes": sum(path.stat().st_size for path in archives if path.is_file())}


def install_optional_packs(catalog: dict[str, Any]) -> dict[str, Any]:
    declared = set(catalog.get("packs", {})) - {"core"}
    if declared != set(OPTIONAL_PACKS):
        return check("FAIL", "installed optional-pack set differs from the probe allowlist",
                     expected=list(OPTIONAL_PACKS), observed=sorted(declared))
    if not Path(PACK_HELPER).is_file() or not os.access(PACK_HELPER, os.X_OK):
        return check("FAIL", "fixed installed app-pack helper is missing or not executable")
    helper_policy = _read_text(PACK_SOURCE)
    no_download_declared = '"--no-download"' in helper_policy and '"apt-get"' in helper_policy
    if not no_download_declared:
        return check("FAIL", "installed app-pack helper does not expose the expected APT --no-download policy")
    results = {}
    for pack in OPTIONAL_PACKS:
        cache = _pack_cache_snapshot(pack)
        execution = command(["/usr/bin/sudo", "-n", "--", PACK_HELPER, pack], timeout=1800)
        cache_after = _pack_cache_snapshot(pack)
        try:
            log = Path("/var/log/herizon/app-packs") / f"{pack}.log"
            log_tail = log.read_text(encoding="utf-8", errors="replace")[-16000:] if log.is_file() else ""
        except OSError:
            log_tail = ""
        results[pack] = check(
            "PASS" if execution["exit_code"] == 0 else "FAIL",
            "fixed sudo app-pack helper invoked; app_packs.py declares APT --no-download",
            execution, cache_before=cache, cache_after=cache_after, no_download_policy_source_sha256=(
                hashlib.sha256(PACK_SOURCE.read_bytes()).hexdigest() if PACK_SOURCE.is_file() else None
            ), helper_log_tail=log_tail,
        )
    passed = all(item["status"] == "PASS" for item in results.values())
    return check("PASS" if passed else "FAIL", "optional package helper runs", packs=results,
                 apt_no_download_source_checked=True,
                 apt_network_behavior="NOT_CHECKED independently; helper source fixes apt-get --no-download")


def _xfconf(argv: list[str]) -> dict[str, Any]:
    executable = _tool_available("xfconf-query")
    if not executable:
        return {"status": "NOT_CHECKED", "reason": "xfconf-query unavailable outside an active XFCE user session"}
    return command([executable, *argv], timeout=20)


def current_panel_settings() -> dict[str, Any]:
    listing = _xfconf(["--channel", "xfce4-panel", "--list", "--verbose"])
    if isinstance(listing, dict) and listing.get("status") == "NOT_CHECKED":
        return check("NOT_CHECKED", listing["reason"])
    return check("PASS" if listing["exit_code"] == 0 else "NOT_CHECKED",
                 "current XFCE panel properties observed; this is not a GUI action", listing)


def _boot_id() -> str:
    return _read_text(Path("/proc/sys/kernel/random/boot_id")).strip()


def _persistence_root() -> Path:
    return Path.home() / ".local/state/herizon/installed-qualification"


def _xfconf_value(channel: str, prop: str) -> str | None:
    result = _xfconf(["--channel", channel, "--property", prop])
    if isinstance(result, dict) and result.get("status") == "NOT_CHECKED":
        return None
    return result["stdout"].strip() if result["exit_code"] == 0 else None


def _xfconf_snapshot(channel: str, prop: str) -> dict[str, Any]:
    result = _xfconf(["--channel", channel, "--property", prop])
    if isinstance(result, dict) and result.get("status") == "NOT_CHECKED":
        return {"status": "NOT_CHECKED", "exists": None, "value": None,
                "detail": result.get("reason", "xfconf-query is unavailable")}
    if result.get("timed_out") or result.get("exit_code") is None:
        return {"status": "NOT_CHECKED", "exists": None, "value": None,
                "detail": "XFConf property state could not be read reliably"}
    if result.get("exit_code") == 0:
        return {"status": "PASS", "exists": True, "value": result.get("stdout", "").rstrip("\n")}
    stderr = result.get("stderr", "")
    if re.search(r"property .* does not exist", stderr, re.IGNORECASE):
        return {"status": "PASS", "exists": False, "value": None}
    return {"status": "FAIL", "exists": None, "value": None,
            "detail": "XFConf property state could not be determined"}


def _write_xfconf_snapshot(channel: str, prop: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    if (not isinstance(snapshot, dict) or snapshot.get("status") != "PASS"
            or type(snapshot.get("exists")) is not bool
            or (snapshot["exists"] and not isinstance(snapshot.get("value"), str))):
        return check("FAIL", "saved XFConf property state is invalid; refusing to change it")
    if snapshot["exists"]:
        result = _xfconf(["--channel", channel, "--property", prop, "--create", "--type", "string",
                          "--set", snapshot["value"]])
    else:
        result = _xfconf(["--channel", channel, "--property", prop, "--reset"])
    if isinstance(result, dict) and result.get("status") == "NOT_CHECKED":
        return check("NOT_CHECKED", result.get("reason", "xfconf-query is unavailable"), result)
    return check("PASS" if result.get("exit_code") == 0 else "FAIL",
                 "XFConf property restored" if result.get("exit_code") == 0 else "XFConf property restore failed", result)


def trusted_theme_stylesheet(theme_name: str, themes_root: Path = Path("/usr/share/themes")) -> Path | None:
    """Resolve only a regular GTK stylesheet fully contained in the trusted system theme tree."""
    if (type(theme_name) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}", theme_name)
            or theme_name in {".", ".."} or ".." in theme_name or "/" in theme_name or "\\" in theme_name):
        return None
    try:
        root_info = themes_root.lstat()
        if not stat.S_ISDIR(root_info.st_mode) or stat.S_ISLNK(root_info.st_mode):
            return None
        theme_dir = themes_root / theme_name
        gtk_dir = theme_dir / "gtk-3.0"
        stylesheet = gtk_dir / "gtk.css"
        if (not stat.S_ISDIR(theme_dir.lstat().st_mode) or theme_dir.is_symlink()
                or not stat.S_ISDIR(gtk_dir.lstat().st_mode) or gtk_dir.is_symlink()
                or not stat.S_ISREG(stylesheet.lstat().st_mode) or stylesheet.is_symlink()):
            return None
        resolved_root = themes_root.resolve(strict=True)
        resolved = stylesheet.resolve(strict=True)
        resolved.relative_to(resolved_root)
        return resolved
    except (OSError, ValueError):
        return None


def fixture_theme_css(theme_name: str, base_stylesheet: Path,
                      themes_root: Path = Path("/usr/share/themes")) -> str:
    trusted = trusted_theme_stylesheet(theme_name, themes_root)
    if trusted is None or base_stylesheet.resolve(strict=True) != trusted:
        raise ValueError("A real installed GTK base stylesheet is required")
    resolved = base_stylesheet.resolve(strict=True)
    if not resolved.is_absolute() or base_stylesheet.is_symlink():
        raise ValueError("A real installed GTK base stylesheet is required")
    return (f'@import url("{resolved.as_uri()}");\n'
            'window.herizon-persistence-probe { background-color: #0e1b23; color: #e5edf3; }\n'
            'window.herizon-persistence-probe button { background-color: #79d4d9; color: #102126; }\n')


def _valid_png(path: Path) -> bool:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or not 33 <= info.st_size <= 64 * 1024 * 1024:
            return False
        data = path.read_bytes()
    except OSError:
        return False
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return False
    offset, saw_header, saw_data, saw_end = 8, False, False, False
    header = None
    compressed = bytearray()
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset:offset + 4])[0]
        end = offset + 12 + length
        if length > 64 * 1024 * 1024 or end > len(data):
            return False
        kind = data[offset + 4:offset + 8]
        chunk = data[offset + 4:offset + 8 + length]
        expected_crc = struct.unpack(">I", data[offset + 8 + length:end])[0]
        if zlib.crc32(chunk) & 0xffffffff != expected_crc:
            return False
        if kind == b"IHDR":
            if length != 13:
                return False
            width, height = struct.unpack(">II", data[offset + 8:offset + 16])
            bit_depth, color_type, compression, filtering, interlace = data[offset + 16:offset + 21]
            valid_depths = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8},
                            4: {8, 16}, 6: {8, 16}}
            if (not width or not height or width > 16384 or height > 16384
                    or bit_depth not in valid_depths.get(color_type, set())
                    or compression != 0 or filtering != 0 or interlace != 0):
                return False
            header = (width, height, bit_depth, color_type)
            saw_header = True
        elif kind == b"IDAT":
            compressed.extend(data[offset + 8:offset + 8 + length])
            saw_data = True
        elif kind == b"IEND":
            saw_end = length == 0 and end == len(data)
            break
        offset = end
    if not (saw_header and saw_data and saw_end and header):
        return False
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[header[3]]
    bytes_per_row = (header[0] * channels * header[2] + 7) // 8
    expected_size = (bytes_per_row + 1) * header[1]
    if expected_size > 64 * 1024 * 1024:
        return False
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(bytes(compressed), expected_size + 1)
        if decoder.unconsumed_tail:
            return False
        raw += decoder.flush()
    except zlib.error:
        return False
    if not decoder.eof or decoder.unused_data or len(raw) != expected_size:
        return False
    return all(raw[row * (bytes_per_row + 1)] <= 4 for row in range(header[1]))


def _png_dimensions(path: Path) -> tuple[int, int] | None:
    try:
        with path.open("rb") as stream:
            header = stream.read(24)
        if len(header) != 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
            return None
        width, height = struct.unpack(">II", header[16:24])
        return width, height
    except OSError:
        return None


def _capture_desktop_screenshot(path: Path) -> dict[str, Any]:
    executable = shutil.which("scrot")
    if executable is None:
        return check("NOT_CHECKED", "installed scrot is unavailable; desktop screenshot was not captured")
    try:
        if path.exists() or path.is_symlink():
            return check("FAIL", "refusing to overwrite an existing persistence screenshot", path=str(path))
        path.parent.mkdir(parents=True, exist_ok=True)
        execution = command([str(Path(executable).resolve(strict=True)), str(path)], timeout=30)
    except OSError as exc:
        return check("FAIL", f"desktop screenshot capture failed: {type(exc).__name__}", path=str(path))
    valid = execution.get("exit_code") == 0 and _valid_png(path)
    return check("PASS" if valid else "FAIL",
                 "desktop screenshot is a valid PNG" if valid else "desktop screenshot command did not produce a valid PNG",
                 execution, path=str(path), valid_png=valid)


def _gtk_theme_render_check(theme_name: str | None, token: str | None,
                            output_path: Path | None = None) -> dict[str, Any]:
    probe_path = Path(__file__).with_name("gtk_theme_probe.py")
    python = shutil.which("python3")
    output = Path(output_path) if output_path is not None else (
        _persistence_root() / f"gtk-render-{uuid.uuid4().hex}.png")
    if (not python or not probe_path.is_file() or probe_path.is_symlink()
            or output.exists() or output.is_symlink()):
        return check("NOT_CHECKED", "installed GTK3 render observer or safe output path is unavailable",
                     theme_name=theme_name, fixture_token=token)
    try:
        argv = [str(Path(python).resolve(strict=True)), str(probe_path.resolve(strict=True))]
        if theme_name is not None:
            argv.extend(["--theme", theme_name])
        argv.extend(["--output", str(output)])
        execution = command(argv, timeout=15)
    except OSError as exc:
        return check("NOT_CHECKED", f"GTK render observer could not start: {type(exc).__name__}",
                     theme_name=theme_name, fixture_token=token)
    if execution.get("timed_out") or execution.get("exit_code") is None:
        return check("NOT_CHECKED", "GTK render observer did not finish within its bounded window",
                     theme_name=theme_name, fixture_token=token, execution=execution)
    stdout = execution.get("stdout")
    if not isinstance(stdout, str) or len(stdout.encode("utf-8", errors="replace")) > 8192:
        return check("FAIL", "GTK render observer returned oversized or invalid metadata",
                     theme_name=theme_name, fixture_token=token)
    try:
        record = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return check("FAIL", "GTK render observer metadata was malformed",
                     theme_name=theme_name, fixture_token=token)
    status = record.get("status") if isinstance(record, dict) else None
    if status == "NOT_CHECKED" and execution.get("exit_code") != 0:
        allowed_unchecked = {"missing_display", "not_x11_session", "missing_gtk_binding", "gtk_init_failed",
                             "missing_gtk_settings", "theme_name_unavailable", "window_not_mapped_or_drawn",
                             "window_bounds_invalid", "window_pixels_unavailable", "gtk_event_loop_timeout"}
        if (record.get("schema") != "herizon-gtk-theme-render-v1"
                or record.get("reason") not in allowed_unchecked
                or set(record) - {"schema", "status", "reason", "expected_theme", "observed_theme"}):
            return check("FAIL", "GTK render observer returned invalid NOT_CHECKED metadata",
                         theme_name=theme_name, fixture_token=token)
        return check("NOT_CHECKED", f"GTK render observer unavailable: {record['reason']}",
                     theme_name=theme_name, fixture_token=token, observer=record)
    if status != "PASS" or execution.get("exit_code") != 0:
        return check("FAIL", "GTK render observer did not verify the requested widget render",
                     theme_name=theme_name, fixture_token=token, observer=record)
    expected_fields = {"schema", "status", "reason", "expected_theme", "observed_theme", "theme_stable",
                       "backend", "window", "widgets", "draw_frames", "pixels", "png"}
    if set(record) != expected_fields:
        return check("FAIL", "GTK render observer metadata had unexpected or missing fields",
                     theme_name=theme_name, fixture_token=token)
    observed = record.get("observed_theme")
    window, pixels, png = record.get("window"), record.get("pixels"), record.get("png")
    if (record.get("schema") != "herizon-gtk-theme-render-v1" or record.get("reason") != "render_verified"
            or record.get("backend") != "x11" or record.get("theme_stable") is not True
            or not isinstance(observed, str) or not observed.strip()
            or (record.get("expected_theme") is not None and record.get("expected_theme") != theme_name)
            or (theme_name is not None and observed != theme_name)
            or not isinstance(window, dict) or set(window) != {"title", "mapped", "width", "height"}
            or window.get("title") != "Herizon GTK Render Probe" or window.get("mapped") is not True
            or type(window.get("width")) is not int or not 160 <= window["width"] <= 900
            or type(window.get("height")) is not int or not 120 <= window["height"] <= 700
            or record.get("widgets") != ["GtkLabel", "GtkEntry", "GtkButton"]
            or type(record.get("draw_frames")) is not int or record["draw_frames"] < 2
            or not isinstance(pixels, dict) or set(pixels) != {"sample_count", "unique_colors"}
            or type(pixels.get("sample_count")) is not int or pixels["sample_count"] < 64
            or type(pixels.get("unique_colors")) is not int or pixels["unique_colors"] < 4
            or not isinstance(png, dict) or set(png) != {"bytes", "sha256", "width", "height"}
            or type(png.get("bytes")) is not int or not 100 <= png["bytes"] <= 8 * 1024 * 1024
            or type(png.get("width")) is not int or not 160 <= png["width"] <= 1800
            or type(png.get("height")) is not int or not 120 <= png["height"] <= 1400
            or not isinstance(png.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", png["sha256"])):
        return check("FAIL", "GTK render observer did not bind theme, widgets, frames, and pixels",
                     theme_name=theme_name, fixture_token=token)
    try:
        file_stat = output.lstat()
        capture_hash = hashlib.sha256(output.read_bytes()).hexdigest()
        dimensions = _png_dimensions(output)
    except OSError:
        dimensions, capture_hash, file_stat = None, None, None
    capture_ok = (file_stat is not None and stat.S_ISREG(file_stat.st_mode)
                  and file_stat.st_size == png["bytes"] and capture_hash == png["sha256"]
                  and dimensions == (png["width"], png["height"]) and _valid_png(output))
    if not capture_ok:
        return check("FAIL", "GTK capture file did not match its independently checked PNG receipt",
                     theme_name=theme_name, fixture_token=token)
    return check("PASS", "GTK theme, mapped widgets, draw frames, and captured pixels were verified",
                 theme_name=theme_name, fixture_token=token, observer=record,
                 capture=str(output), capture_sha256=capture_hash, capture_bytes=file_stat.st_size)


def _theme_name_is_safe(name: Any) -> bool:
    return (type(name) is str and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}", name))
            and name not in {".", ".."} and ".." not in name and "/" not in name and "\\" not in name)


def _valid_property_snapshot(value: Any) -> bool:
    return (isinstance(value, dict) and value.get("status") == "PASS"
            and type(value.get("exists")) is bool
            and (value["exists"] and isinstance(value.get("value"), str)
                 or not value["exists"] and value.get("value") is None))


def _write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _load_persistence_manifest() -> tuple[Path, dict[str, Any]]:
    path = _persistence_root() / "persistence.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    token = manifest.get("token")
    if (manifest.get("schema") != "herizon-persistence-probe-v2"
            or not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token)):
        raise ValueError("persistence receipt is not a supported, safely restorable probe")
    expected_theme = f"Herizon Qualification {token}"
    expected_theme_dir = Path.home() / ".themes" / expected_theme
    expected_panel = f"/herizon-qualification/{token}"
    expected_document = Path.home() / "Documents" / f"Herizon-Qualification-{token}.txt"
    expected_sentinel = _persistence_root() / "sentinel.json"
    expected_css = expected_theme_dir / "gtk-3.0" / "gtk.css"
    if (manifest.get("theme_name") != expected_theme or Path(manifest.get("theme_dir", "")) != expected_theme_dir
            or manifest.get("panel_property") != expected_panel or Path(manifest.get("document", "")) != expected_document
            or Path(manifest.get("sentinel", "")) != expected_sentinel
            or manifest.get("panel_channel") != "xfce4-panel" or manifest.get("panel_marker") != token
            or Path(manifest.get("fixture_theme_css", "")) != expected_css
            or not re.fullmatch(r"[0-9a-f]{64}", str(manifest.get("theme_css_sha256", "")))
            or not _valid_property_snapshot(manifest.get("previous_theme"))
            or not _valid_property_snapshot(manifest.get("previous_panel"))):
        raise ValueError("persistence receipt paths or saved XFConf state are invalid")
    return path, manifest


def _cleanup_fixture_theme(manifest: dict[str, Any]) -> dict[str, Any]:
    theme_dir = Path(manifest["theme_dir"])
    themes_home = Path.home() / ".themes"
    try:
        if theme_dir.is_symlink():
            return check("FAIL", "qualification theme path is a symlink; fixture CSS was preserved")
        if not theme_dir.exists():
            return check("PASS", "qualification fixture theme is already absent")
        if themes_home.is_symlink() or not themes_home.resolve(strict=True).is_relative_to(Path.home().resolve(strict=True)):
            return check("FAIL", "user theme directory is not safely contained; fixture CSS was preserved")
        if theme_dir.is_symlink() or not theme_dir.resolve(strict=True).is_relative_to(themes_home.resolve(strict=True)):
            return check("FAIL", "qualification theme path is unsafe; fixture CSS was preserved")
        css_path = Path(manifest["fixture_theme_css"])
        if css_path.is_symlink() or not css_path.is_file():
            return check("FAIL", "qualification theme CSS changed; fixture was preserved")
        if hashlib.sha256(css_path.read_bytes()).hexdigest() != manifest["theme_css_sha256"]:
            return check("FAIL", "qualification theme CSS changed; fixture was preserved")
        if {path.name for path in theme_dir.iterdir()} != {"gtk-3.0"}:
            return check("FAIL", "qualification theme contains unexpected files; it was preserved")
        gtk_dir = theme_dir / "gtk-3.0"
        if gtk_dir.is_symlink() or not gtk_dir.is_dir() or {path.name for path in gtk_dir.iterdir()} != {"gtk.css"}:
            return check("FAIL", "qualification theme contains unexpected files; it was preserved")
        css_path.unlink()
        gtk_dir.rmdir()
        theme_dir.rmdir()
        return check("PASS", "removed only the unchanged qualification theme created by this probe")
    except (OSError, KeyError, ValueError) as exc:
        return check("FAIL", f"qualification theme cleanup failed: {type(exc).__name__}")


def _restore_saved_configuration(manifest: dict[str, Any]) -> dict[str, Any]:
    theme_write = _write_xfconf_snapshot("xsettings", "/Net/ThemeName", manifest["previous_theme"])
    panel_write = _write_xfconf_snapshot(manifest["panel_channel"], manifest["panel_property"], manifest["previous_panel"])
    theme_read = _xfconf_snapshot("xsettings", "/Net/ThemeName")
    panel_read = _xfconf_snapshot(manifest["panel_channel"], manifest["panel_property"])
    theme_ok = _valid_property_snapshot(theme_read) and all(
        theme_read[key] == manifest["previous_theme"][key] for key in ("exists", "value"))
    panel_ok = _valid_property_snapshot(panel_read) and all(
        panel_read[key] == manifest["previous_panel"][key] for key in ("exists", "value"))
    settings_ok = theme_write.get("status") == panel_write.get("status") == "PASS" and theme_ok and panel_ok
    cleanup = _cleanup_fixture_theme(manifest)
    screenshot = _capture_desktop_screenshot(_persistence_root() / f"restored-{uuid.uuid4().hex}.png")
    rendered = _gtk_theme_render_check(
        manifest["previous_theme"].get("value") if manifest["previous_theme"].get("exists") else None, None)
    status = "FAIL" if (not settings_ok or cleanup.get("status") == "FAIL"
                         or screenshot.get("status") == "FAIL" or rendered.get("status") == "FAIL") else (
        "PASS" if settings_ok and cleanup.get("status") == "PASS"
        and screenshot.get("status") == "PASS" and rendered.get("status") == "PASS" else "NOT_CHECKED")
    return check(status, "previous theme and panel settings were restored and read back" if settings_ok
                 else "previous theme or panel settings could not be restored exactly",
                 theme_write=theme_write, panel_write=panel_write, theme_readback=theme_read,
                 panel_readback=panel_read, cleanup=cleanup, screenshot=screenshot, render=rendered,
                 exact_readback=bool(theme_ok and panel_ok))


def restore_persistence() -> dict[str, Any]:
    try:
        manifest_path, manifest = _load_persistence_manifest()
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return check("FAIL", f"persistence restoration refused: {type(exc).__name__}")
    restoration = _restore_saved_configuration(manifest)
    manifest["restoration"] = restoration
    manifest["restored_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    _write_manifest(manifest_path, manifest)
    return check(restoration["status"], restoration["detail"], restoration=restoration,
                 manifest=str(manifest_path))


def prepare_persistence() -> dict[str, Any]:
    boot_id = _boot_id()
    if not boot_id:
        return check("FAIL", "cannot read current boot ID; persistence baseline was not prepared")
    state_root = _persistence_root()
    manifest_path = state_root / "persistence.json"
    sentinel_path = state_root / "sentinel.json"
    if manifest_path.exists() or sentinel_path.exists():
        return check("FAIL", "persistence artifacts already exist; refusing to overwrite previous user data",
                     manifest=str(manifest_path))
    token = uuid.uuid4().hex
    docs = Path.home() / "Documents"
    try:
        if not stat.S_ISDIR(docs.lstat().st_mode) or docs.is_symlink():
            return check("FAIL", "Documents must already be a real user directory; no directory was created")
    except OSError:
        return check("FAIL", "Documents is unavailable; no directory was created")
    document = docs / f"Herizon-Qualification-{token}.txt"
    target_theme = f"Herizon Qualification {token}"
    themes_home = Path.home() / ".themes"
    try:
        if themes_home.exists() and (themes_home.is_symlink() or not stat.S_ISDIR(themes_home.lstat().st_mode)
                                     or not themes_home.resolve(strict=True).is_relative_to(Path.home().resolve(strict=True))):
            return check("FAIL", "user themes directory is unsafe; persistence was not changed")
    except OSError:
        return check("FAIL", "user themes directory could not be verified; persistence was not changed")
    theme_dir = themes_home / target_theme
    panel_prop = f"/herizon-qualification/{token}"
    previous_theme = _xfconf_snapshot("xsettings", "/Net/ThemeName")
    previous_panel = _xfconf_snapshot("xfce4-panel", panel_prop)
    if not _valid_property_snapshot(previous_theme) or not _valid_property_snapshot(previous_panel):
        return check("NOT_CHECKED", "could not record the exact prior theme and panel property state")
    candidates = []
    current_theme = previous_theme.get("value") if previous_theme.get("exists") else None
    if _theme_name_is_safe(current_theme):
        candidates.append(current_theme)
    if "Greybird-dark" not in candidates:
        candidates.append("Greybird-dark")
    themes_root = Path("/usr/share/themes")
    base_theme = next(((name, trusted_theme_stylesheet(name, themes_root)) for name in candidates
                       if trusted_theme_stylesheet(name, themes_root) is not None), None)
    if base_theme is None:
        return check("NOT_CHECKED", "no safe installed GTK base stylesheet is available; persistence was not changed")
    base_name, base_stylesheet = base_theme
    if state_root.exists() or state_root.is_symlink():
        return check("FAIL", "persistence state already exists; refusing to overwrite previous qualification evidence",
                     manifest=str(manifest_path))
    if document.exists() or document.is_symlink() or theme_dir.exists() or theme_dir.is_symlink():
        return check("FAIL", "generated fixture path already exists; refusing to overwrite it")
    machine_id = _read_text(Path("/etc/machine-id")).strip()
    if not machine_id:
        return check("FAIL", "machine ID unavailable; persistence baseline was not prepared")
    try:
        state_root.mkdir(parents=True, exist_ok=False, mode=0o700)
        os.chmod(state_root, 0o700)
    except OSError as exc:
        return check("FAIL", f"persistence state directory could not be created: {type(exc).__name__}")
    before_shot = _capture_desktop_screenshot(state_root / f"before-{token}.png")
    manifest = {
        "schema": "herizon-persistence-probe-v2", "token": token,
        "baseline_boot_id": boot_id, "machine_id": machine_id,
        "later_boot_ids": [], "successful_later_boot_ids": [],
        "document": str(document), "sentinel": str(sentinel_path), "state_root": str(state_root),
        "theme_name": target_theme, "theme_dir": str(theme_dir),
        "theme_base_name": base_name, "theme_base_stylesheet": str(base_stylesheet),
        "previous_theme": previous_theme, "panel_channel": "xfce4-panel",
        "panel_property": panel_prop, "panel_marker": token, "previous_panel": previous_panel,
        "before_screenshot": before_shot, "verification_history": [],
        "prepared_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    _write_manifest(manifest_path, manifest)
    theme_write = panel_write = None
    after_shot = render = None
    error_detail = None
    restoration = None
    passed = False
    try:
        marker = {"token": token, "machine_id": machine_id, "created_boot_id": boot_id}
        sentinel_path.write_text(json.dumps(marker, sort_keys=True) + "\n", encoding="utf-8")
        document.write_text(f"Herizon persistence qualification token: {token}\n", encoding="utf-8")
        theme_dir.mkdir(parents=True, exist_ok=False)
        gtk = theme_dir / "gtk-3.0"
        gtk.mkdir()
        css_path = gtk / "gtk.css"
        css = fixture_theme_css(base_name, base_stylesheet, themes_root)
        css_path.write_text(css, encoding="utf-8")
        manifest["theme_css_sha256"] = hashlib.sha256(css_path.read_bytes()).hexdigest()
        manifest["fixture_theme_css"] = str(css_path)
        _write_manifest(manifest_path, manifest)
        if before_shot.get("status") != "PASS":
            error_detail = ("baseline desktop screenshot capture failed" if before_shot.get("status") == "FAIL"
                            else "baseline desktop screenshot was not checked")
        else:
            theme_write = _write_xfconf_snapshot("xsettings", "/Net/ThemeName",
                                                  {"status": "PASS", "exists": True, "value": target_theme})
            panel_write = _write_xfconf_snapshot("xfce4-panel", panel_prop,
                                                  {"status": "PASS", "exists": True, "value": token})
            theme_read = _xfconf_snapshot("xsettings", "/Net/ThemeName")
            panel_read = _xfconf_snapshot("xfce4-panel", panel_prop)
            after_shot = _capture_desktop_screenshot(state_root / f"fixture-{token}.png")
            render = _gtk_theme_render_check(target_theme, token)
            config_ok = (theme_write.get("status") == panel_write.get("status") == "PASS"
                         and _valid_property_snapshot(theme_read) and theme_read.get("value") == target_theme
                         and _valid_property_snapshot(panel_read) and panel_read.get("value") == token)
            manifest.update(theme_write=theme_write, panel_write=panel_write,
                            theme_readback=theme_read, panel_readback=panel_read,
                            after_screenshot=after_shot, render=render)
            if not config_ok:
                error_detail = "XFConf theme or panel marker failed exact readback"
            elif after_shot.get("status") == "FAIL" or render.get("status") == "FAIL":
                error_detail = "desktop screenshot or GTK render check failed"
            elif before_shot.get("status") != "PASS" or after_shot.get("status") != "PASS" or render.get("status") != "PASS":
                error_detail = "screenshot or GTK theme/widget render is not fully checked"
        passed = error_detail is None
    except Exception as exc:
        error_detail = f"persistence preparation failed: {type(exc).__name__}"
        passed = False
    finally:
        if not passed:
            try:
                restoration = _restore_saved_configuration(manifest)
            except Exception as exc:
                restoration = check("FAIL", f"persistence restoration failed: {type(exc).__name__}")
            manifest["restoration"] = restoration
            manifest["preparation_error"] = error_detail or "preparation did not complete"
            manifest["restored_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            _write_manifest(manifest_path, manifest)
    if not passed:
        status = "FAIL" if restoration.get("status") == "FAIL" or error_detail and "failed" in error_detail else "NOT_CHECKED"
        return check(status, error_detail or "persistence theme render was not checked",
                     manifest=str(manifest_path), manifest_data=manifest,
                     baseline_boot_id=boot_id, theme_write=theme_write, panel_write=panel_write,
                     before_screenshot=before_shot, after_screenshot=after_shot, render=render,
                     restoration=restoration, later_boot_ids_required=2)
    manifest["status"] = "BASELINE_PREPARED"
    _write_manifest(manifest_path, manifest)
    return check("NOT_CHECKED", "baseline prepared; persistence across two later boots is not established",
                 manifest=str(manifest_path), baseline_boot_id=boot_id,
                 document=str(document), theme=theme_write, panel=panel_write,
                 before_screenshot=before_shot, after_screenshot=after_shot, render=render,
                 preparation_status="PASS", phase="baseline", later_boot_ids_required=2)


def verify_persistence() -> dict[str, Any]:
    try:
        manifest_path, manifest = _load_persistence_manifest()
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return check("FAIL", f"persistence manifest unavailable or unsafe: {type(exc).__name__}")
    current = _boot_id()
    if not current:
        return check("NOT_CHECKED", "current boot ID unavailable")
    if current == manifest.get("baseline_boot_id"):
        return check("NOT_CHECKED", "same boot as baseline; persistence across reboot is not established",
                     current_boot_id=current, baseline_boot_id=manifest.get("baseline_boot_id"),
                     distinct_later_boot_ids=len(set(manifest.get("later_boot_ids", []))))
    sentinel_path = Path(manifest["sentinel"])
    document = Path(manifest["document"])
    sentinel = _json_object({"stdout": _read_text(sentinel_path)})
    doc_ok = document.is_file() and manifest["token"] in _read_text(document)
    state_ok = (isinstance(sentinel, dict) and sentinel.get("token") == manifest["token"]
                and sentinel.get("machine_id") == manifest.get("machine_id"))
    current_machine_id = _read_text(Path("/etc/machine-id")).strip()
    machine_id_survived = bool(current_machine_id) and current_machine_id == manifest.get("machine_id")
    theme_read = _xfconf_snapshot("xsettings", "/Net/ThemeName")
    panel_read = _xfconf_snapshot(manifest["panel_channel"], manifest["panel_property"])
    theme_ok = _valid_property_snapshot(theme_read) and theme_read.get("exists") is True and theme_read.get("value") == manifest["theme_name"]
    panel_ok = _valid_property_snapshot(panel_read) and panel_read.get("exists") is True and panel_read.get("value") == manifest["panel_marker"]
    css_path = Path(manifest["fixture_theme_css"])
    css_ok = False
    try:
        css_ok = (not css_path.is_symlink() and css_path.is_file()
                  and hashlib.sha256(css_path.read_bytes()).hexdigest() == manifest["theme_css_sha256"])
    except OSError:
        pass
    screenshot = _capture_desktop_screenshot(_persistence_root() / f"verify-{current}-{uuid.uuid4().hex}.png")
    rendered = _gtk_theme_render_check(manifest["theme_name"], manifest["token"])
    checks = {"user_document": doc_ok, "herizon_state": state_ok,
              "machine_id_survived": machine_id_survived,
              "custom_theme_xfconf": theme_ok, "panel_xfconf_marker": panel_ok,
              "fixture_theme_unchanged": css_ok, "desktop_screenshot_valid": screenshot.get("status") == "PASS",
              "gtk_theme_widget_rendered": rendered.get("status") == "PASS"}
    manifest.setdefault("later_boot_ids", [])
    manifest.setdefault("successful_later_boot_ids", [])
    manifest.setdefault("verification_history", [])
    manifest["later_boot_ids"] = sorted(set(manifest["later_boot_ids"]) | {current})
    passed_now = all(checks.values())
    if passed_now and current not in manifest["successful_later_boot_ids"]:
        manifest["successful_later_boot_ids"].append(current)
        manifest["successful_later_boot_ids"].sort()
    manifest["verification_history"].append({
        "boot_id": current, "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(), "checks": checks,
        "theme_readback": theme_read, "panel_readback": panel_read,
        "screenshot": screenshot, "render": rendered,
    })
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    later_boot_ids = sorted(set(manifest["successful_later_boot_ids"]) - {manifest.get("baseline_boot_id")})
    if not passed_now:
        hard_failure = (not all(checks.values()) and any(
            value is False for value in (doc_ok, state_ok, machine_id_survived, theme_ok, panel_ok, css_ok))
            or screenshot.get("status") == "FAIL" or rendered.get("status") == "FAIL")
        status = "FAIL" if hard_failure else "NOT_CHECKED"
        detail = ("one or more persistence markers, theme, or XFConf values did not survive this boot"
                  if hard_failure else "persistence was observed, but screenshot or GTK theme rendering is not checked")
    elif len(later_boot_ids) >= 2:
        restoration = _restore_saved_configuration(manifest)
        manifest["restoration"] = restoration
        manifest["restored_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        manifest["final_status"] = restoration.get("status")
        _write_manifest(manifest_path, manifest)
        status = restoration.get("status", "NOT_CHECKED")
        detail = ("all markers survived two distinct boots; original theme and panel state restored"
                  if status == "PASS" else "two distinct boots observed; restoration or desktop render remains unverified")
    else:
        status = "NOT_CHECKED" if screenshot.get("status") != "FAIL" and rendered.get("status") != "FAIL" else "FAIL"
        detail = ("markers survived this distinct boot, but two distinct later boot IDs are required"
                  if screenshot.get("status") == "PASS" and rendered.get("status") == "PASS"
                  else "this boot's screenshot or GTK theme rendering is not fully checked")
    return check(status, detail, current_boot_id=current, baseline_boot_id=manifest.get("baseline_boot_id"),
                 checks=checks, distinct_later_boot_ids=later_boot_ids,
                 later_boot_ids_required=2, manifest=str(manifest_path), screenshot=screenshot,
                 render=rendered, restoration=manifest.get("restoration"))


def boot_acceptance_record_passed(acceptance: Any) -> bool:
    """Accept only the real guest's peer-checked IPC path, never a component probe."""
    if not isinstance(acceptance, dict) or acceptance.get("state") != "PASS":
        return False
    installed = acceptance.get("installed_guest")
    return (acceptance.get("scope") == "installed-guest-ipc" and isinstance(installed, dict)
            and installed.get("state") == "PASS")


def run_boot_acceptance() -> dict[str, Any]:
    before = default_assistance_state(os.getuid())
    if before["status"] != "PASS":
        return check("NOT_CHECKED", "installed IPC acceptance skipped because existing service status is unavailable",
                     assistance_state_before=before)
    if not before.get("core_enabled") or before.get("privacy_paused"):
        return check("NOT_CHECKED", "installed IPC acceptance preserved the user's disabled or paused core choice",
                     assistance_state_before=before)
    script = Path("/opt/herizon/boot_acceptance.py")
    if not script.is_file():
        return check("NOT_CHECKED", "installed boot_acceptance.py is missing", assistance_state_before=before)
    execution = command(["/usr/bin/python3", str(script)], timeout=1800,
                        env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
    acceptance = None
    for line in execution["stdout"].splitlines():
        if line.startswith("HERIZON_ACCEPTANCE_JSON="):
            try:
                acceptance = json.loads(line.partition("=")[2])
            except json.JSONDecodeError:
                pass
    passed = (execution["exit_code"] == 0
              and boot_acceptance_record_passed(acceptance))
    return check(
        "PASS" if passed else ("NOT_CHECKED" if execution["exit_code"] is None else "FAIL"),
        "existing installed IPC service acceptance; no second model owner or preference changes",
        execution, acceptance=acceptance, assistance_state_before=before,
        installed_guest_scope="peer-checked service only", production_qualification="NOT_CHECKED",
        gpu="NOT_CHECKED", voice="NOT_CHECKED",
    )


def _diagnostic_for(name: str, value: Any) -> list[str]:
    lines = [f"[{name}] status={value.get('status', 'NOT_CHECKED')} detail={value.get('detail', '')}"]
    def descend(prefix: str, obj: Any) -> None:
        if isinstance(obj, dict):
            if "argv" in obj:
                lines.append(f"$ {' '.join(map(str, obj['argv']))}")
                lines.append(f"exit={obj.get('exit_code')} timeout={obj.get('timed_out')} duration={obj.get('duration_seconds')}s")
                if obj.get("stdout"):
                    lines.extend(["stdout:", str(obj["stdout"])[-20000:]])
                if obj.get("stderr"):
                    lines.extend(["stderr:", str(obj["stderr"])[-20000:]])
            else:
                for key, child in obj.items():
                    if key in {"packages", "acceptance", "verification_history", "checks"}:
                        continue
                    descend(f"{prefix}.{key}", child)
        elif isinstance(obj, list):
            for index, child in enumerate(obj):
                descend(f"{prefix}[{index}]", child)
    descend(name, value)
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="receipt output (default: user Herizon state)")
    parser.add_argument("--install-packs", action="store_true", help="install all named optional packs using the fixed offline helper")
    parser.add_argument("--include-ai", action="store_true", help="query the existing session core over peer-checked IPC")
    persistence = parser.add_mutually_exclusive_group()
    persistence.add_argument("--prepare-persistence", action="store_true", help="write named user-document/state/theme/panel sentinels for later reboot verification")
    persistence.add_argument("--verify-persistence", action="store_true", help="record this boot and verify persistence against a prepared baseline")
    persistence.add_argument("--restore-persistence", action="store_true", help="restore and read back the exact theme and panel settings saved by the probe")
    args = parser.parse_args(argv)

    started = dt.datetime.now(dt.timezone.utc).isoformat()
    host = host_snapshot()
    if host["preflight"]["status"] != "PASS":
        receipt = {
            "schema": "herizon-installed-qualification-v1", "started_at": started,
            "status": "FAIL", "host": host,
            "required": {}, "optional": {
                "gui": check("NOT_CHECKED", "preflight failed; GUI action belongs to the separate visual acceptance"),
                "trained_production": check("NOT_CHECKED", "preflight failed; no AI or production qualification attempted"),
                "gpu": check("NOT_CHECKED", "preflight failed"), "voice": check("NOT_CHECKED", "preflight failed"),
            },
            "authentication": {"actual_password_or_authentication_ui": "NOT_CHECKED"},
            "reason": "host preflight failed; no tool checks or mutations were run",
        }
        print(json.dumps(receipt, indent=2, sort_keys=True))
        return 1

    receipt_path, log_path = _receipt_paths(args.output)
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    catalog = None
    required: dict[str, Any] = {}
    optional: dict[str, Any] = {
        "gui": check("NOT_CHECKED", "ordinary desktop UI and launchers require separate visual observation"),
        "trained_production": check("NOT_CHECKED", "production qualification is not established by this probe"),
        "gpu": check("NOT_CHECKED", "GPU qualification is outside the CPU-only installed probe"),
        "voice": check("NOT_CHECKED", "voice assets and hardware are outside this probe"),
    }
    try:
        catalog = _read_catalog()
        required["catalog"] = check("PASS", "installed selection catalog has exactly 226 unique Debian package names",
                                    path=str(CATALOG), selection_count=len(catalog["entries"]),
                                    core_count=EXPECTED_CORE_COUNT, optional_count=EXPECTED_OPTIONAL_COUNT,
                                    optional_packs=list(OPTIONAL_PACKS),
                                    cybersecurity_packages=sorted(entry["name"] for entry in catalog["entries"]
                                                                  if entry.get("pack") == "cybersecurity"))
        required["runtime_status"] = cli_status()
        required["herizon_selftest"] = cli_selftest()
        before_inventory = package_inventory(catalog)
        required["base_package_inventory"] = before_inventory
        required["app_pack_versions_readback"] = app_pack_version_readback(catalog)
        required["assistance_core_initial_state"] = default_assistance_state(host["uid"])
        optional["panel_settings"] = current_panel_settings()
        optional["assistance_core_initial_state"] = required["assistance_core_initial_state"]
        if args.install_packs:
            optional["pack_installation"] = install_optional_packs(catalog)
            optional["package_inventory_after_packs"] = package_inventory(catalog)
            after = optional["package_inventory_after_packs"]
            optional["all_226_selections_installed"] = check(
                "PASS" if _all_selections_installed(after) else "FAIL",
                "actual dpkg state after optional pack attempts",
                installed_count=after["installed_count"], expected=EXPECTED_SELECTION_COUNT,
                complete_version_and_dpkg_evidence=_all_selections_installed(after),
            )
            optional["app_pack_versions_readback_before_packs"] = required["app_pack_versions_readback"]
            required["app_pack_versions_readback"] = app_pack_version_readback(catalog)
        else:
            optional["pack_installation"] = check(
                "NOT_CHECKED", "optional packs were not installed; pass --install-packs for fixed helper transactions",
                helper="/usr/local/bin/herizon-app-pack", apt_mode="--no-download",
                cache={pack: _pack_cache_snapshot(pack) for pack in OPTIONAL_PACKS},
            )
        optional["installed_tool_features"], optional["suricata_ruleset"] = feature_checks()
        if args.prepare_persistence:
            optional["persistence"] = prepare_persistence()
        elif args.verify_persistence:
            optional["persistence"] = verify_persistence()
        elif args.restore_persistence:
            optional["persistence"] = restore_persistence()
        else:
            optional["persistence"] = check(
                "NOT_CHECKED", "use --prepare-persistence once, then --verify-persistence after each graceful reboot",
            )
        if args.include_ai:
            optional["installed_assistance_acceptance"] = run_boot_acceptance()
        else:
            optional["installed_assistance_acceptance"] = check(
                "NOT_CHECKED", "opt-in only; pass --include-ai to exercise the existing peer-checked session core",
                assistance_state_before=optional["assistance_core_initial_state"],
            )
    except Exception as exc:
        required["probe_execution"] = check("FAIL", f"{type(exc).__name__}: {exc}")

    aggregate = aggregate_receipt_status(
        required, optional, install_packs=args.install_packs, include_ai=args.include_ai,
        persistence_requested=args.prepare_persistence or args.verify_persistence or args.restore_persistence,
    )
    overall = aggregate["status"]
    receipt = {
        "schema": "herizon-installed-qualification-v1", "started_at": started,
        "finished_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "status": overall, "host": host, "required": required, "optional": optional,
        "authentication": authentication_configuration(host["username"]),
        "preflight_failures": [], "required_failures": aggregate["required_failures"],
        "required_not_checked": aggregate["required_not_checked"],
        "opt_in_failures": aggregate["opt_in_failures"],
        "limitations": {
            "gui_actions": "NOT_CHECKED: separate UI observer required",
            "actual_password_or_authentication_ui": "NOT_CHECKED: separate caller fixture required before pack-helper UI claims",
            "trained_production": "NOT_CHECKED; boot_acceptance identifies model probes as development_only",
            "gpu": "NOT_CHECKED", "voice": "NOT_CHECKED",
            "network_or_third_party_scanning": "NOT_PERFORMED; Nmap target is 127.0.0.1 and Suricata replays generated local PCAP fixtures only",
            "suricata_production_ruleset": "NOT_CHECKED; the production rule file is not fetched or validated by this probe",
        },
        "receipt_path": str(receipt_path), "diagnostic_log": str(log_path),
    }
    receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    diagnostics = [f"Result: {overall}", f"Host: {host['hostname']} user={host['username']} uid={host['uid']} boot_id={host['boot_id']}"]
    diagnostics.extend(_diagnostic_for("required." + name, value) for name, value in required.items())
    diagnostics.extend(_diagnostic_for("optional." + name, value) for name, value in optional.items())
    log_lines = []
    for section in diagnostics:
        if isinstance(section, list):
            log_lines.extend(section)
        else:
            log_lines.append(section)
    log_path.write_text("\n".join(log_lines).rstrip() + "\n", encoding="utf-8")
    print(json.dumps({"status": overall, "receipt": str(receipt_path), "diagnostic_log": str(log_path)}, sort_keys=True))
    return 0 if overall == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
