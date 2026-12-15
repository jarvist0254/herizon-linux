"""Hermetic contract test pinning the exact 196-row frozen app-pack-versions.tsv.

Standalone re-encoding of the frozen app-pack version contract enforced by
os_image/installed/install_frozen_app_pack_cache.py (``_parse_versions``):

  * the file must be strict UTF-8, canonical LF only (no CR anywhere), end with "\\n";
  * the first line is exactly "pack\\tpackage\\tversion" (header mismatch -> reject);
  * every data row is exactly 3 tab-separated fields with no empty field;
  * the package token matches ^[a-z0-9][a-z0-9+.-]*$  (installer PACK_NAME rule);
  * the version token matches ^[A-Za-z0-9.+:~-]+$     (installer VERSION_TOKEN rule);
  * the pack must be one of the ten optional catalog packs ("core" is rejected);
  * no duplicate (pack, package) in the file;
  * the final (pack, package) key set equals the catalog's optional direct set
    (196 pairs) - no missing, no extra rows - and equals the signed manifest's
    196 direct_packages (pack, package, version) triples.

All data below was embedded at development time (verified with hashlib/json over
the primary sources on 2026-10-07); the test is fully hermetic and never reads
vm-lab paths at runtime.

Provenance of the embedded constants:
  * file     vm-lab/releases/1.2.0/candidate-20261006-r1/app-pack-versions.tsv
  * sha256   e6117a1406fa0744542f6c1f594525cb400684e7914891148ccbb305027e2b54
  * bytes    6504, 197 newlines (header + 196 rows + trailing LF), no CR
  * catalog  os_image/app_catalog.json: 226 entries = 30 core + 196 optional
  * manifest actual-frozen-cache-manifest-002.json: files[?].path
    "app-pack-versions.tsv" = {bytes: 6504, sha256: e6117a...};
    signed_closure_evidence.direct_packages = 196 entries with unique
    (pack, package) and architecture split {"amd64": 159, "all": 37};
    the TSV triple set and the manifest triple set are equal.
"""

from __future__ import annotations

import hashlib
import re

import pytest

# ---------------------------------------------------------------------------
# Embedded frozen data (verified equal to the primary sources at dev time)
# ---------------------------------------------------------------------------

REAL_TSV_SHA256 = "e6117a1406fa0744542f6c1f594525cb400684e7914891148ccbb305027e2b54"
REAL_TSV_BYTES = 6504

# Per-pack optional counts - identical in the catalog entries, the TSV rows and
# the manifest direct_packages (all verified equal at dev time).
REAL_PACK_COUNTS = {
    "office": 12,
    "creative": 26,
    "development": 46,
    "internet": 21,
    "media": 17,
    "accessibility": 16,
    "system": 13,
    "games": 15,
    "science": 15,
    "cybersecurity": 15,
}

HEADER = "pack\tpackage\tversion"

# Exact rows of the signed frozen TSV, one line per element, in file order,
# WITHOUT trailing newlines.  tsv_text(REAL_TSV_LINES) reproduces the signed
# file bytes exactly (proven by the sha256/length round-trip test below).
REAL_TSV_LINES = [
    'office\tlibreoffice-writer\t4:25.2.3-2+deb13u8',
    'office\tlibreoffice-calc\t4:25.2.3-2+deb13u8',
    'office\tlibreoffice-impress\t4:25.2.3-2+deb13u8',
    'office\tlibreoffice-draw\t4:25.2.3-2+deb13u8',
    'office\tlibreoffice-math\t4:25.2.3-2+deb13u8',
    'office\tlibreoffice-gtk3\t4:25.2.3-2+deb13u8',
    'office\tlibreoffice-help-en-us\t4:25.2.3-2+deb13u8',
    'office\thunspell-en-us\t1:2020.12.07-4',
    'office\thyphen-en-us\t2.8.8-7',
    'office\tmythes-en-us\t1:25.2.3-1',
    'office\tabiword\t3.0.6~dfsg-1',
    'office\tgnumeric\t1.12.57-1.1+b1',
    'creative\tgimp\t3.0.4-3+deb13u11',
    'creative\tinkscape\t1.4-6',
    'creative\tkrita\t1:5.2.9+dfsg-1+deb13u1',
    'creative\tblender\t4.3.2+dfsg-2',
    'creative\tdarktable\t5.0.1-2',
    'creative\tshotwell\t0.32.10-1',
    'creative\tmypaint\t2.0.1-12',
    'creative\taudacity\t3.7.3+dfsg-1',
    'creative\tardour\t1:8.12.0+ds-1',
    'creative\tkdenlive\t24.12.3-2+deb13u1',
    'creative\tshotcut\t25.03.29+ds-1',
    'creative\tpitivi\t2023.03-2+b1',
    'creative\thandbrake\t1.9.2+ds1-1',
    'creative\timagemagick\t8:7.1.1.43+dfsg1-1+deb13u12',
    'creative\tffmpeg\t7:7.1.5-0+deb13u1',
    'creative\tobs-studio\t30.2.3+dfsg-3',
    'creative\tsimplescreenrecorder\t0.4.4-6',
    'creative\tscribus\t1.6.3+dfsg-0.2+b2',
    'creative\tdia\t0.98+git20250126-2',
    'creative\tfreecad\t1.0.0+dfsg-8+deb13u3',
    'creative\tmeshlab\t2022.02+dfsg1-1',
    'creative\topenscad\t2021.01-8',
    'creative\tfontforge\t1:20230101~dfsg-4+b1',
    'creative\tfont-manager\t0.9.4-2',
    'creative\tgcolor3\t2.4.0-2+b1',
    'creative\tflameshot\t12.1.0+ds-2',
    'development\tgit\t1:2.47.3-0+deb13u1',
    'development\tgitk\t1:2.47.3-0+deb13u1',
    'development\tgit-gui\t1:2.47.3-0+deb13u1',
    'development\tbuild-essential\t12.12',
    'development\tgcc\t4:14.2.0-1',
    'development\tg++\t4:14.2.0-1',
    'development\tmake\t4.4.1-2',
    'development\tcmake\t3.31.6-2',
    'development\tmeson\t1.7.0-1',
    'development\tninja-build\t1.12.1-1',
    'development\tpkg-config\t1.8.1-4',
    'development\tgdb\t16.3-1',
    'development\tvalgrind\t1:3.24.0-3',
    'development\tstrace\t6.13+ds-1',
    'development\tltrace\t0.7.91~git20230705.8eabf68-4+b1',
    'development\tpython3\t3.13.5-1',
    'development\tpython3-venv\t3.13.5-1',
    'development\tpython3-pip\t25.1.1+dfsg-1',
    'development\tpython3-dev\t3.13.5-1',
    'development\tpython3-tk\t3.13.5-1',
    'development\tpython3-pytest\t8.3.5-2',
    'development\tpython3-pyside6.qtwidgets\t6.8.2.1-4',
    'development\tnodejs\t20.19.2+dfsg-1+deb13u3',
    'development\tnpm\t9.2.0~ds1-3',
    'development\tdefault-jdk\t2:1.21-76',
    'development\trustc\t1.85.1+dfsg1-1+deb13u1',
    'development\tcargo\t1.85.1+dfsg1-1+deb13u1',
    'development\tgolang-go\t2:1.24~2',
    'development\tsqlite3\t3.46.1-7+deb13u2',
    'development\tsqlitebrowser\t3.13.0-1+b1',
    'development\tmeld\t3.22.3-1',
    'development\tgeany\t2.0-2',
    'development\tvim\t2:9.1.1230-2',
    'development\temacs-nox\t1:30.1+1-6+deb13u1',
    'development\tshellcheck\t0.10.0-1',
    'development\tfd-find\t10.2.0-1+b5',
    'development\tripgrep\t14.1.1-1+b4',
    'development\tfzf\t0.60.3-1+b2',
    'development\tbat\t0.25.0-2+b2',
    'development\tneovim\t0.10.4-8',
    'development\tjq\t1.7.1-6+deb13u4',
    'development\tgit-lfs\t3.6.1-1+deb13u1',
    'development\tbtop\t1.3.2-0.1',
    'development\tpipx\t1.7.1-1',
    'development\tjust\t1.40.0-1+b1',
    'development\tzoxide\t0.9.7-1+b1',
    'internet\tchromium\t154.0.8037.92-1~deb13u1',
    'internet\tchromium-l10n\t154.0.8037.92-1~deb13u1',
    'internet\tthunderbird\t1:140.17.0esr-1~deb13u1',
    'internet\tevolution\t3.56.2-0+deb13u1',
    'internet\tfilezilla\t3.68.1-1',
    'internet\tremmina\t1.4.39+dfsg-1+deb13u1',
    'internet\ttigervnc-viewer\t1.15.0+dfsg-2.1~deb13u1',
    'internet\tfreerdp3-x11\t3.15.0+dfsg-2.1+deb13u3',
    'internet\ttransmission-gtk\t4.1.0~beta2+dfsg-3+deb13u2',
    'internet\tqbittorrent\t5.1.0-2',
    'internet\thexchat\t2.16.2-1+b6',
    'internet\tpidgin\t2.14.14-1',
    'internet\tnheko\t0.12.0+~0.10.0+~1.0.0+~0.3.1-4+b4',
    'internet\tcurl\t8.14.1-2+deb13u5',
    'internet\twget\t1.25.0-2',
    'internet\taria2\t1.37.0+debian-3',
    'internet\topenssh-client\t1:10.0p1-7+deb13u4',
    'internet\twireguard-tools\t1.0.20210914-3',
    'internet\topenvpn\t2.6.14-1+deb13u3',
    'internet\tnetwork-manager-openvpn\t1.12.3-1~deb13u1',
    'internet\tnetwork-manager-openvpn-gnome\t1.12.3-1~deb13u1',
    'media\tvlc\t3.0.24-0+deb13u1',
    'media\tmpv\t0.40.0-3+deb13u1',
    'media\tparole\t4.18.2-1',
    'media\trhythmbox\t3.4.8-1+b1',
    'media\tquodlibet\t4.6.0-6',
    'media\tclementine\t1.4.1+git27-g658f34ec4+dfsg-3',
    'media\tstrawberry\t1.2.10-2',
    'media\tplayerctl\t2.4.1-3',
    'media\tpulseaudio-utils\t17.0+dfsg1-2+b1',
    'media\tpipewire-audio\t1.4.2-1',
    'media\twireplumber\t0.5.8-2',
    'media\tbrasero\t3.12.3-4',
    'media\tasunder\t3.0.1+ds-1+b1',
    'media\tsound-juicer\t3.40.0-3',
    'media\tcheese\t44.1-5',
    'media\tguvcview\t2.2.1-1',
    'media\thandbrake-cli\t1.9.2+ds1-1',
    'accessibility\torca\t48.1-1+deb13u2',
    'accessibility\tonboard\t1.4.1-10',
    'accessibility\tespeak-ng\t1.52.0+dfsg-5',
    'accessibility\tspeech-dispatcher\t0.12.0-5',
    'accessibility\tfonts-noto-core\t20201225-2',
    'accessibility\tfonts-noto-color-emoji\t2.051-0+deb13u1',
    'accessibility\tfonts-noto-cjk\t1:20240730+repack1-1',
    'accessibility\tfonts-noto-extra\t20201225-2',
    'accessibility\tfonts-opendyslexic\t20160623-4',
    'accessibility\tmaliit-keyboard\t2.3.1-6',
    'accessibility\tat-spi2-core\t2.56.2-1+deb13u2',
    'accessibility\tmagnus\t1:1.0.3-4',
    'accessibility\tyasr\t0.6.9-11+b1',
    'accessibility\tfestival\t1:2.5.0-11',
    'accessibility\tfestvox-kallpc16k\t2.4-1',
    'accessibility\tspeechd-up\t0.5~20110719-15',
    'system\tsynaptic\t0.91.7',
    'system\tgdebi\t0.9.5.8',
    'system\tapt-file\t3.3',
    'system\tdebfoster\t2.8-1',
    'system\tncdu\t1.22-1',
    'system\tbaobab\t48.0-2+b1',
    'system\tgparted\t1.6.0-2',
    'system\tgnome-disk-utility\t46.1-2+b1',
    'system\ttimeshift\t24.06.6-2',
    'system\tdeja-dup\t45.2-3+b1',
    'system\tbleachbit\t4.6.2-2',
    'system\tgufw\t24.04.0-3',
    'system\tufw\t0.36.2-9',
    'games\taisleriot\t1:3.22.35-1',
    'games\tgnome-mahjongg\t1:48.1-2+b1',
    'games\tgnome-mines\t1:48.1-2+b1',
    'games\tgnome-sudoku\t1:48.1-1',
    'games\tgnome-chess\t1:48.0-1+b1',
    'games\tgnome-klotski\t1:3.38.2-4+b1',
    'games\tgnome-nibbles\t1:4.2.2-1',
    'games\tgnome-robots\t1:41.2-2',
    'games\tgnome-taquin\t3.38.1-4',
    'games\tgnome-tetravex\t1:3.38.2-5',
    'games\tgnome-2048\t3.38.2-5+b1',
    'games\tsupertuxkart\t1.4+dfsg-5+b1',
    'games\twesnoth\t1:1.18.5-1',
    'games\tminetest\t5.10.0+dfsg-5+deb13u1',
    'games\t0ad\t0.27.0-2+b1',
    'science\toctave-image\t2.16.0-2',
    'science\toctave-signal\t1.4.6-1',
    'science\tr-base\t4.5.0-3',
    'science\tr-cran-ggplot2\t3.5.1+dfsg-1',
    'science\tr-cran-dplyr\t1.1.4-4',
    'science\tgnuplot\t6.0.2+dfsg1-1',
    'science\tpython3-numpy\t1:2.2.4+ds-1',
    'science\tpython3-scipy\t1.15.3-1',
    'science\tpython3-matplotlib\t3.10.1+dfsg1-4',
    'science\tpython3-sympy\t1.13.3-5',
    'science\tmaxima\t5.47.0-7',
    'science\twxmaxima\t24.02.1-1+b2',
    'science\tqgis\t3.40.6+dfsg-1',
    'science\toctave\t9.4.0-1',
    'science\toctave-control\t4.1.1-1',
    'cybersecurity\tnmap\t7.98+dfsg-1~bpo13+1',
    'cybersecurity\twireshark\t4.4.19-0+deb13u1',
    'cybersecurity\ttshark\t4.4.19-0+deb13u1',
    'cybersecurity\ttcpdump\t4.99.5-2',
    'cybersecurity\tyara\t4.5.2-1',
    'cybersecurity\tbinwalk\t2.4.3+dfsg1-2+deb13u1',
    'cybersecurity\tsleuthkit\t4.12.1+dfsg-3',
    'cybersecurity\tffuf\t2.1.0-1+b9',
    'cybersecurity\tgobuster\t3.6.0-1+b10',
    'cybersecurity\tbind9-dnsutils\t1:9.20.29-1~deb13u1',
    'cybersecurity\twhois\t5.6.3',
    'cybersecurity\tnetcat-openbsd\t1.229-1',
    'cybersecurity\tlynis\t3.1.4-1',
    'cybersecurity\tauditd\t1:4.0.2-2+deb13u1',
    'cybersecurity\tsuricata\t1:8.0.7-1~bpo13+1',
]

# (pack, package, version) triples from the signed manifest's direct_packages,
# embedded in manifest order.  Set-equal to the TSV rows (verified at dev time).
REAL_MANIFEST_TRIPLES = [
    ('accessibility', 'at-spi2-core', '2.56.2-1+deb13u2'),
    ('accessibility', 'espeak-ng', '1.52.0+dfsg-5'),
    ('accessibility', 'festival', '1:2.5.0-11'),
    ('accessibility', 'festvox-kallpc16k', '2.4-1'),
    ('accessibility', 'fonts-noto-cjk', '1:20240730+repack1-1'),
    ('accessibility', 'fonts-noto-color-emoji', '2.051-0+deb13u1'),
    ('accessibility', 'fonts-noto-core', '20201225-2'),
    ('accessibility', 'fonts-noto-extra', '20201225-2'),
    ('accessibility', 'fonts-opendyslexic', '20160623-4'),
    ('accessibility', 'magnus', '1:1.0.3-4'),
    ('accessibility', 'maliit-keyboard', '2.3.1-6'),
    ('accessibility', 'onboard', '1.4.1-10'),
    ('accessibility', 'orca', '48.1-1+deb13u2'),
    ('accessibility', 'speech-dispatcher', '0.12.0-5'),
    ('accessibility', 'speechd-up', '0.5~20110719-15'),
    ('accessibility', 'yasr', '0.6.9-11+b1'),
    ('creative', 'ardour', '1:8.12.0+ds-1'),
    ('creative', 'audacity', '3.7.3+dfsg-1'),
    ('creative', 'blender', '4.3.2+dfsg-2'),
    ('creative', 'darktable', '5.0.1-2'),
    ('creative', 'dia', '0.98+git20250126-2'),
    ('creative', 'ffmpeg', '7:7.1.5-0+deb13u1'),
    ('creative', 'flameshot', '12.1.0+ds-2'),
    ('creative', 'font-manager', '0.9.4-2'),
    ('creative', 'fontforge', '1:20230101~dfsg-4+b1'),
    ('creative', 'freecad', '1.0.0+dfsg-8+deb13u3'),
    ('creative', 'gcolor3', '2.4.0-2+b1'),
    ('creative', 'gimp', '3.0.4-3+deb13u11'),
    ('creative', 'handbrake', '1.9.2+ds1-1'),
    ('creative', 'imagemagick', '8:7.1.1.43+dfsg1-1+deb13u12'),
    ('creative', 'inkscape', '1.4-6'),
    ('creative', 'kdenlive', '24.12.3-2+deb13u1'),
    ('creative', 'krita', '1:5.2.9+dfsg-1+deb13u1'),
    ('creative', 'meshlab', '2022.02+dfsg1-1'),
    ('creative', 'mypaint', '2.0.1-12'),
    ('creative', 'obs-studio', '30.2.3+dfsg-3'),
    ('creative', 'openscad', '2021.01-8'),
    ('creative', 'pitivi', '2023.03-2+b1'),
    ('creative', 'scribus', '1.6.3+dfsg-0.2+b2'),
    ('creative', 'shotcut', '25.03.29+ds-1'),
    ('creative', 'shotwell', '0.32.10-1'),
    ('creative', 'simplescreenrecorder', '0.4.4-6'),
    ('cybersecurity', 'auditd', '1:4.0.2-2+deb13u1'),
    ('cybersecurity', 'bind9-dnsutils', '1:9.20.29-1~deb13u1'),
    ('cybersecurity', 'binwalk', '2.4.3+dfsg1-2+deb13u1'),
    ('cybersecurity', 'ffuf', '2.1.0-1+b9'),
    ('cybersecurity', 'gobuster', '3.6.0-1+b10'),
    ('cybersecurity', 'lynis', '3.1.4-1'),
    ('cybersecurity', 'netcat-openbsd', '1.229-1'),
    ('cybersecurity', 'nmap', '7.98+dfsg-1~bpo13+1'),
    ('cybersecurity', 'sleuthkit', '4.12.1+dfsg-3'),
    ('cybersecurity', 'suricata', '1:8.0.7-1~bpo13+1'),
    ('cybersecurity', 'tcpdump', '4.99.5-2'),
    ('cybersecurity', 'tshark', '4.4.19-0+deb13u1'),
    ('cybersecurity', 'whois', '5.6.3'),
    ('cybersecurity', 'wireshark', '4.4.19-0+deb13u1'),
    ('cybersecurity', 'yara', '4.5.2-1'),
    ('development', 'bat', '0.25.0-2+b2'),
    ('development', 'btop', '1.3.2-0.1'),
    ('development', 'build-essential', '12.12'),
    ('development', 'cargo', '1.85.1+dfsg1-1+deb13u1'),
    ('development', 'cmake', '3.31.6-2'),
    ('development', 'default-jdk', '2:1.21-76'),
    ('development', 'emacs-nox', '1:30.1+1-6+deb13u1'),
    ('development', 'fd-find', '10.2.0-1+b5'),
    ('development', 'fzf', '0.60.3-1+b2'),
    ('development', 'g++', '4:14.2.0-1'),
    ('development', 'gcc', '4:14.2.0-1'),
    ('development', 'gdb', '16.3-1'),
    ('development', 'geany', '2.0-2'),
    ('development', 'git', '1:2.47.3-0+deb13u1'),
    ('development', 'git-gui', '1:2.47.3-0+deb13u1'),
    ('development', 'git-lfs', '3.6.1-1+deb13u1'),
    ('development', 'gitk', '1:2.47.3-0+deb13u1'),
    ('development', 'golang-go', '2:1.24~2'),
    ('development', 'jq', '1.7.1-6+deb13u4'),
    ('development', 'just', '1.40.0-1+b1'),
    ('development', 'ltrace', '0.7.91~git20230705.8eabf68-4+b1'),
    ('development', 'make', '4.4.1-2'),
    ('development', 'meld', '3.22.3-1'),
    ('development', 'meson', '1.7.0-1'),
    ('development', 'neovim', '0.10.4-8'),
    ('development', 'ninja-build', '1.12.1-1'),
    ('development', 'nodejs', '20.19.2+dfsg-1+deb13u3'),
    ('development', 'npm', '9.2.0~ds1-3'),
    ('development', 'pipx', '1.7.1-1'),
    ('development', 'pkg-config', '1.8.1-4'),
    ('development', 'python3', '3.13.5-1'),
    ('development', 'python3-dev', '3.13.5-1'),
    ('development', 'python3-pip', '25.1.1+dfsg-1'),
    ('development', 'python3-pyside6.qtwidgets', '6.8.2.1-4'),
    ('development', 'python3-pytest', '8.3.5-2'),
    ('development', 'python3-tk', '3.13.5-1'),
    ('development', 'python3-venv', '3.13.5-1'),
    ('development', 'ripgrep', '14.1.1-1+b4'),
    ('development', 'rustc', '1.85.1+dfsg1-1+deb13u1'),
    ('development', 'shellcheck', '0.10.0-1'),
    ('development', 'sqlite3', '3.46.1-7+deb13u2'),
    ('development', 'sqlitebrowser', '3.13.0-1+b1'),
    ('development', 'strace', '6.13+ds-1'),
    ('development', 'valgrind', '1:3.24.0-3'),
    ('development', 'vim', '2:9.1.1230-2'),
    ('development', 'zoxide', '0.9.7-1+b1'),
    ('games', '0ad', '0.27.0-2+b1'),
    ('games', 'aisleriot', '1:3.22.35-1'),
    ('games', 'gnome-2048', '3.38.2-5+b1'),
    ('games', 'gnome-chess', '1:48.0-1+b1'),
    ('games', 'gnome-klotski', '1:3.38.2-4+b1'),
    ('games', 'gnome-mahjongg', '1:48.1-2+b1'),
    ('games', 'gnome-mines', '1:48.1-2+b1'),
    ('games', 'gnome-nibbles', '1:4.2.2-1'),
    ('games', 'gnome-robots', '1:41.2-2'),
    ('games', 'gnome-sudoku', '1:48.1-1'),
    ('games', 'gnome-taquin', '3.38.1-4'),
    ('games', 'gnome-tetravex', '1:3.38.2-5'),
    ('games', 'minetest', '5.10.0+dfsg-5+deb13u1'),
    ('games', 'supertuxkart', '1.4+dfsg-5+b1'),
    ('games', 'wesnoth', '1:1.18.5-1'),
    ('internet', 'aria2', '1.37.0+debian-3'),
    ('internet', 'chromium', '154.0.8037.92-1~deb13u1'),
    ('internet', 'chromium-l10n', '154.0.8037.92-1~deb13u1'),
    ('internet', 'curl', '8.14.1-2+deb13u5'),
    ('internet', 'evolution', '3.56.2-0+deb13u1'),
    ('internet', 'filezilla', '3.68.1-1'),
    ('internet', 'freerdp3-x11', '3.15.0+dfsg-2.1+deb13u3'),
    ('internet', 'hexchat', '2.16.2-1+b6'),
    ('internet', 'network-manager-openvpn', '1.12.3-1~deb13u1'),
    ('internet', 'network-manager-openvpn-gnome', '1.12.3-1~deb13u1'),
    ('internet', 'nheko', '0.12.0+~0.10.0+~1.0.0+~0.3.1-4+b4'),
    ('internet', 'openssh-client', '1:10.0p1-7+deb13u4'),
    ('internet', 'openvpn', '2.6.14-1+deb13u3'),
    ('internet', 'pidgin', '2.14.14-1'),
    ('internet', 'qbittorrent', '5.1.0-2'),
    ('internet', 'remmina', '1.4.39+dfsg-1+deb13u1'),
    ('internet', 'thunderbird', '1:140.17.0esr-1~deb13u1'),
    ('internet', 'tigervnc-viewer', '1.15.0+dfsg-2.1~deb13u1'),
    ('internet', 'transmission-gtk', '4.1.0~beta2+dfsg-3+deb13u2'),
    ('internet', 'wget', '1.25.0-2'),
    ('internet', 'wireguard-tools', '1.0.20210914-3'),
    ('media', 'asunder', '3.0.1+ds-1+b1'),
    ('media', 'brasero', '3.12.3-4'),
    ('media', 'cheese', '44.1-5'),
    ('media', 'clementine', '1.4.1+git27-g658f34ec4+dfsg-3'),
    ('media', 'guvcview', '2.2.1-1'),
    ('media', 'handbrake-cli', '1.9.2+ds1-1'),
    ('media', 'mpv', '0.40.0-3+deb13u1'),
    ('media', 'parole', '4.18.2-1'),
    ('media', 'pipewire-audio', '1.4.2-1'),
    ('media', 'playerctl', '2.4.1-3'),
    ('media', 'pulseaudio-utils', '17.0+dfsg1-2+b1'),
    ('media', 'quodlibet', '4.6.0-6'),
    ('media', 'rhythmbox', '3.4.8-1+b1'),
    ('media', 'sound-juicer', '3.40.0-3'),
    ('media', 'strawberry', '1.2.10-2'),
    ('media', 'vlc', '3.0.24-0+deb13u1'),
    ('media', 'wireplumber', '0.5.8-2'),
    ('office', 'abiword', '3.0.6~dfsg-1'),
    ('office', 'gnumeric', '1.12.57-1.1+b1'),
    ('office', 'hunspell-en-us', '1:2020.12.07-4'),
    ('office', 'hyphen-en-us', '2.8.8-7'),
    ('office', 'libreoffice-calc', '4:25.2.3-2+deb13u8'),
    ('office', 'libreoffice-draw', '4:25.2.3-2+deb13u8'),
    ('office', 'libreoffice-gtk3', '4:25.2.3-2+deb13u8'),
    ('office', 'libreoffice-help-en-us', '4:25.2.3-2+deb13u8'),
    ('office', 'libreoffice-impress', '4:25.2.3-2+deb13u8'),
    ('office', 'libreoffice-math', '4:25.2.3-2+deb13u8'),
    ('office', 'libreoffice-writer', '4:25.2.3-2+deb13u8'),
    ('office', 'mythes-en-us', '1:25.2.3-1'),
    ('science', 'gnuplot', '6.0.2+dfsg1-1'),
    ('science', 'maxima', '5.47.0-7'),
    ('science', 'octave', '9.4.0-1'),
    ('science', 'octave-control', '4.1.1-1'),
    ('science', 'octave-image', '2.16.0-2'),
    ('science', 'octave-signal', '1.4.6-1'),
    ('science', 'python3-matplotlib', '3.10.1+dfsg1-4'),
    ('science', 'python3-numpy', '1:2.2.4+ds-1'),
    ('science', 'python3-scipy', '1.15.3-1'),
    ('science', 'python3-sympy', '1.13.3-5'),
    ('science', 'qgis', '3.40.6+dfsg-1'),
    ('science', 'r-base', '4.5.0-3'),
    ('science', 'r-cran-dplyr', '1.1.4-4'),
    ('science', 'r-cran-ggplot2', '3.5.1+dfsg-1'),
    ('science', 'wxmaxima', '24.02.1-1+b2'),
    ('system', 'apt-file', '3.3'),
    ('system', 'baobab', '48.0-2+b1'),
    ('system', 'bleachbit', '4.6.2-2'),
    ('system', 'debfoster', '2.8-1'),
    ('system', 'deja-dup', '45.2-3+b1'),
    ('system', 'gdebi', '0.9.5.8'),
    ('system', 'gnome-disk-utility', '46.1-2+b1'),
    ('system', 'gparted', '1.6.0-2'),
    ('system', 'gufw', '24.04.0-3'),
    ('system', 'ncdu', '1.22-1'),
    ('system', 'synaptic', '0.91.7'),
    ('system', 'timeshift', '24.06.6-2'),
    ('system', 'ufw', '0.36.2-9'),
]

# The catalog's optional direct set: (pack, name) for every non-core entry (196).
REAL_CATALOG_OPTIONAL = [
    ('accessibility', 'at-spi2-core'),
    ('accessibility', 'espeak-ng'),
    ('accessibility', 'festival'),
    ('accessibility', 'festvox-kallpc16k'),
    ('accessibility', 'fonts-noto-cjk'),
    ('accessibility', 'fonts-noto-color-emoji'),
    ('accessibility', 'fonts-noto-core'),
    ('accessibility', 'fonts-noto-extra'),
    ('accessibility', 'fonts-opendyslexic'),
    ('accessibility', 'magnus'),
    ('accessibility', 'maliit-keyboard'),
    ('accessibility', 'onboard'),
    ('accessibility', 'orca'),
    ('accessibility', 'speech-dispatcher'),
    ('accessibility', 'speechd-up'),
    ('accessibility', 'yasr'),
    ('creative', 'ardour'),
    ('creative', 'audacity'),
    ('creative', 'blender'),
    ('creative', 'darktable'),
    ('creative', 'dia'),
    ('creative', 'ffmpeg'),
    ('creative', 'flameshot'),
    ('creative', 'font-manager'),
    ('creative', 'fontforge'),
    ('creative', 'freecad'),
    ('creative', 'gcolor3'),
    ('creative', 'gimp'),
    ('creative', 'handbrake'),
    ('creative', 'imagemagick'),
    ('creative', 'inkscape'),
    ('creative', 'kdenlive'),
    ('creative', 'krita'),
    ('creative', 'meshlab'),
    ('creative', 'mypaint'),
    ('creative', 'obs-studio'),
    ('creative', 'openscad'),
    ('creative', 'pitivi'),
    ('creative', 'scribus'),
    ('creative', 'shotcut'),
    ('creative', 'shotwell'),
    ('creative', 'simplescreenrecorder'),
    ('cybersecurity', 'auditd'),
    ('cybersecurity', 'bind9-dnsutils'),
    ('cybersecurity', 'binwalk'),
    ('cybersecurity', 'ffuf'),
    ('cybersecurity', 'gobuster'),
    ('cybersecurity', 'lynis'),
    ('cybersecurity', 'netcat-openbsd'),
    ('cybersecurity', 'nmap'),
    ('cybersecurity', 'sleuthkit'),
    ('cybersecurity', 'suricata'),
    ('cybersecurity', 'tcpdump'),
    ('cybersecurity', 'tshark'),
    ('cybersecurity', 'whois'),
    ('cybersecurity', 'wireshark'),
    ('cybersecurity', 'yara'),
    ('development', 'bat'),
    ('development', 'btop'),
    ('development', 'build-essential'),
    ('development', 'cargo'),
    ('development', 'cmake'),
    ('development', 'default-jdk'),
    ('development', 'emacs-nox'),
    ('development', 'fd-find'),
    ('development', 'fzf'),
    ('development', 'g++'),
    ('development', 'gcc'),
    ('development', 'gdb'),
    ('development', 'geany'),
    ('development', 'git'),
    ('development', 'git-gui'),
    ('development', 'git-lfs'),
    ('development', 'gitk'),
    ('development', 'golang-go'),
    ('development', 'jq'),
    ('development', 'just'),
    ('development', 'ltrace'),
    ('development', 'make'),
    ('development', 'meld'),
    ('development', 'meson'),
    ('development', 'neovim'),
    ('development', 'ninja-build'),
    ('development', 'nodejs'),
    ('development', 'npm'),
    ('development', 'pipx'),
    ('development', 'pkg-config'),
    ('development', 'python3'),
    ('development', 'python3-dev'),
    ('development', 'python3-pip'),
    ('development', 'python3-pyside6.qtwidgets'),
    ('development', 'python3-pytest'),
    ('development', 'python3-tk'),
    ('development', 'python3-venv'),
    ('development', 'ripgrep'),
    ('development', 'rustc'),
    ('development', 'shellcheck'),
    ('development', 'sqlite3'),
    ('development', 'sqlitebrowser'),
    ('development', 'strace'),
    ('development', 'valgrind'),
    ('development', 'vim'),
    ('development', 'zoxide'),
    ('games', '0ad'),
    ('games', 'aisleriot'),
    ('games', 'gnome-2048'),
    ('games', 'gnome-chess'),
    ('games', 'gnome-klotski'),
    ('games', 'gnome-mahjongg'),
    ('games', 'gnome-mines'),
    ('games', 'gnome-nibbles'),
    ('games', 'gnome-robots'),
    ('games', 'gnome-sudoku'),
    ('games', 'gnome-taquin'),
    ('games', 'gnome-tetravex'),
    ('games', 'minetest'),
    ('games', 'supertuxkart'),
    ('games', 'wesnoth'),
    ('internet', 'aria2'),
    ('internet', 'chromium'),
    ('internet', 'chromium-l10n'),
    ('internet', 'curl'),
    ('internet', 'evolution'),
    ('internet', 'filezilla'),
    ('internet', 'freerdp3-x11'),
    ('internet', 'hexchat'),
    ('internet', 'network-manager-openvpn'),
    ('internet', 'network-manager-openvpn-gnome'),
    ('internet', 'nheko'),
    ('internet', 'openssh-client'),
    ('internet', 'openvpn'),
    ('internet', 'pidgin'),
    ('internet', 'qbittorrent'),
    ('internet', 'remmina'),
    ('internet', 'thunderbird'),
    ('internet', 'tigervnc-viewer'),
    ('internet', 'transmission-gtk'),
    ('internet', 'wget'),
    ('internet', 'wireguard-tools'),
    ('media', 'asunder'),
    ('media', 'brasero'),
    ('media', 'cheese'),
    ('media', 'clementine'),
    ('media', 'guvcview'),
    ('media', 'handbrake-cli'),
    ('media', 'mpv'),
    ('media', 'parole'),
    ('media', 'pipewire-audio'),
    ('media', 'playerctl'),
    ('media', 'pulseaudio-utils'),
    ('media', 'quodlibet'),
    ('media', 'rhythmbox'),
    ('media', 'sound-juicer'),
    ('media', 'strawberry'),
    ('media', 'vlc'),
    ('media', 'wireplumber'),
    ('office', 'abiword'),
    ('office', 'gnumeric'),
    ('office', 'hunspell-en-us'),
    ('office', 'hyphen-en-us'),
    ('office', 'libreoffice-calc'),
    ('office', 'libreoffice-draw'),
    ('office', 'libreoffice-gtk3'),
    ('office', 'libreoffice-help-en-us'),
    ('office', 'libreoffice-impress'),
    ('office', 'libreoffice-math'),
    ('office', 'libreoffice-writer'),
    ('office', 'mythes-en-us'),
    ('science', 'gnuplot'),
    ('science', 'maxima'),
    ('science', 'octave'),
    ('science', 'octave-control'),
    ('science', 'octave-image'),
    ('science', 'octave-signal'),
    ('science', 'python3-matplotlib'),
    ('science', 'python3-numpy'),
    ('science', 'python3-scipy'),
    ('science', 'python3-sympy'),
    ('science', 'qgis'),
    ('science', 'r-base'),
    ('science', 'r-cran-dplyr'),
    ('science', 'r-cran-ggplot2'),
    ('science', 'wxmaxima'),
    ('system', 'apt-file'),
    ('system', 'baobab'),
    ('system', 'bleachbit'),
    ('system', 'debfoster'),
    ('system', 'deja-dup'),
    ('system', 'gdebi'),
    ('system', 'gnome-disk-utility'),
    ('system', 'gparted'),
    ('system', 'gufw'),
    ('system', 'ncdu'),
    ('system', 'synaptic'),
    ('system', 'timeshift'),
    ('system', 'ufw'),
]

# The 30 core catalog package names (every one has pack == "core").
REAL_CATALOG_CORE_NAMES = [
    'atril',
    'dbus-x11',
    'evince',
    'file-roller',
    'firefox-esr',
    'fonts-dejavu-core',
    'fonts-liberation2',
    'gnome-keyring',
    'gvfs',
    'gvfs-backends',
    'gvfs-fuse',
    'mate-polkit',
    'mousepad',
    'network-manager-gnome',
    'pavucontrol',
    'ristretto',
    'thunar',
    'xfce4-appfinder',
    'xfce4-notifyd',
    'xfce4-panel',
    'xfce4-power-manager',
    'xfce4-screenshooter',
    'xfce4-session',
    'xfce4-settings',
    'xfce4-taskmanager',
    'xfce4-terminal',
    'xfdesktop4',
    'xfwm4',
    'xinit',
    'xorg',
]

# Architecture split observed among the manifest's 196 direct_packages.
REAL_MANIFEST_ARCH = {"amd64": 159, "all": 37}

# ---------------------------------------------------------------------------
# Standalone re-implementation of the installer's contract rules
# ---------------------------------------------------------------------------

# Literal reproductions of install_frozen_app_pack_cache.py PACK_NAME / VERSION_TOKEN.
_PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9.+:~-]+$")


def tsv_text(rows):
    """Reconstruct canonical TSV bytes from row strings (header + rows + trailing LF)."""
    return (HEADER + "\n" + "\n".join(rows) + "\n").encode("utf-8")


def validate_versions(rows, optional_set, check_set=True):
    """Re-implementation of _parse_versions' row-level and set-level rules.

    ``rows`` is a list of raw line strings as embedded in REAL_TSV_LINES.
    Returns a sorted tuple of violation strings; empty tuple == contract holds.
    """
    violations = []
    seen = {}
    for i, line in enumerate(rows, start=1):
        parts = line.split("\t")
        if len(parts) != 3:
            violations.append(
                f"row {i}: expected 3 tab-separated fields, got {len(parts)}"
            )
            continue
        pack, package, version = parts
        if not all(parts):
            violations.append(f"row {i}: empty field")
        if pack not in REAL_PACK_COUNTS:
            if pack == "core":
                violations.append(
                    f"row {i}: pack {pack!r} is the core pack (core rows rejected)"
                )
            else:
                violations.append(f"row {i}: unknown pack {pack!r}")
        if not _PACKAGE_RE.fullmatch(package):
            violations.append(f"row {i}: invalid package token {package!r}")
        if not _VERSION_RE.fullmatch(version):
            violations.append(f"row {i}: invalid version token {version!r}")
        key = (pack, package)
        if key in seen:
            violations.append(
                f"row {i}: duplicate (pack, package) {key!r} (first at row {seen[key]})"
            )
        else:
            seen[key] = i
    if check_set:
        pairs = set()
        for line in rows:
            parts = line.split("\t")
            if len(parts) == 3:
                pairs.add((parts[0], parts[1]))
        optional = set(optional_set)
        for key in sorted(optional - pairs):
            violations.append(f"missing (pack, name) vs catalog optional: {key!r}")
        for key in sorted(pairs - optional):
            violations.append(f"extra (pack, name) not in catalog optional: {key!r}")
        if len(rows) != len(optional):
            violations.append(f"row count {len(rows)} != optional set size {len(optional)}")
    return tuple(sorted(set(violations)))


def validate_bytes(data, optional_set, check_set=True):
    """Bytes-level canonical-form rules, then the text-level rules."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return ("bytes: not strict UTF-8",)
    violations = []
    if "\r" in text:
        violations.append("bytes: contains CR (\\r), not canonical LF")
    if not text.endswith("\n"):
        violations.append("bytes: does not end with LF")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    if not lines:
        violations.append("header mismatch: empty file")
    elif lines[0] != HEADER:
        violations.append(f"header mismatch: {lines[0]!r}")
    else:
        violations.extend(validate_versions(lines[1:], optional_set, check_set=check_set))
    return tuple(sorted(set(violations)))


# ---------------------------------------------------------------------------
# 1. Exact byte round-trip
# ---------------------------------------------------------------------------

def test_exact_bytes_round_trip_reproduces_signed_file():
    data = tsv_text(REAL_TSV_LINES)
    assert len(data) == REAL_TSV_BYTES
    assert hashlib.sha256(data).hexdigest() == REAL_TSV_SHA256


def test_real_rows_pass_the_embedded_contract():
    # The embedded data is self-consistent: the real rows validate with no violations
    # at both the bytes level and the row/set level.
    assert validate_versions(REAL_TSV_LINES, REAL_CATALOG_OPTIONAL) == ()
    assert validate_bytes(tsv_text(REAL_TSV_LINES), REAL_CATALOG_OPTIONAL) == ()


# ---------------------------------------------------------------------------
# 2. Schema (positive checks over the embedded real rows)
# ---------------------------------------------------------------------------

def test_positive_header_exact():
    header = tsv_text(REAL_TSV_LINES).split(b"\n", 1)[0].decode("utf-8")
    assert header == "pack\tpackage\tversion"


def test_positive_every_row_has_exactly_three_fields_no_empties():
    for row in REAL_TSV_LINES:
        parts = row.split("\t")
        assert len(parts) == 3, row
        assert all(parts), row


def test_positive_tokens_match_installer_regexes():
    for row in REAL_TSV_LINES:
        pack, package, version = row.split("\t")
        assert _PACKAGE_RE.fullmatch(package), package
        assert _VERSION_RE.fullmatch(version), version


def test_positive_packs_are_optional_catalog_packs_no_core():
    packs = {row.split("\t", 1)[0] for row in REAL_TSV_LINES}
    assert packs == set(REAL_PACK_COUNTS)
    assert "core" not in packs


# ---------------------------------------------------------------------------
# 3. Set equality with the real catalog
# ---------------------------------------------------------------------------

def test_set_equality_with_catalog_optional_set():
    pairs = {(row.split("\t")[0], row.split("\t")[1]) for row in REAL_TSV_LINES}
    assert len(REAL_TSV_LINES) == 196
    assert len(REAL_CATALOG_OPTIONAL) == 196
    assert len(pairs) == 196
    assert pairs == set(REAL_CATALOG_OPTIONAL)


def test_per_pack_counts_match_frozen_contract():
    counts = {}
    for row in REAL_TSV_LINES:
        pack = row.split("\t", 1)[0]
        counts[pack] = counts.get(pack, 0) + 1
    assert counts == REAL_PACK_COUNTS
    assert sum(counts.values()) == 196


def test_no_duplicate_pairs_in_real_rows():
    pairs = [tuple(row.split("\t")[:2]) for row in REAL_TSV_LINES]
    assert len(pairs) == len(set(pairs))


# ---------------------------------------------------------------------------
# 4. Version-set equality with the signed manifest
# ---------------------------------------------------------------------------

def test_version_set_equals_manifest_direct_packages():
    triples = {tuple(row.split("\t")) for row in REAL_TSV_LINES}
    assert len(REAL_MANIFEST_TRIPLES) == 196
    assert len(REAL_MANIFEST_TRIPLES) == len(set(REAL_MANIFEST_TRIPLES))
    assert triples == set(REAL_MANIFEST_TRIPLES)


def test_manifest_per_pack_counts_match_contract():
    counts = {}
    for pack, _, _ in REAL_MANIFEST_TRIPLES:
        counts[pack] = counts.get(pack, 0) + 1
    assert counts == REAL_PACK_COUNTS


# ---------------------------------------------------------------------------
# 5. Epochs
# ---------------------------------------------------------------------------

# Two real rows whose versions carry an epoch (text before the first ':').
EPOCH_ROWS = [
    "office\tlibreoffice-writer\t4:25.2.3-2+deb13u8",
    "accessibility\tfestival\t1:2.5.0-11",
]


def test_epochs_are_present_in_real_rows():
    epoch_versions = [
        row.split("\t")[2] for row in REAL_TSV_LINES if ":" in row.split("\t")[2]
    ]
    assert len(epoch_versions) > 0
    for row in EPOCH_ROWS:
        assert row in REAL_TSV_LINES


@pytest.mark.parametrize("version", ["1:2.5.0-11", "4:25.2.3-2+deb13u8"])
def test_epoch_versions_validate_under_installer_token_rule(version):
    assert _VERSION_RE.fullmatch(version) is not None


def test_epoch_synthetic_tsv_validates_row_schema():
    # A synthetic rows list containing the two epoch rows passes every row-level
    # rule (known pack, valid tokens, no duplicates) when set checks are disabled.
    assert validate_versions(list(EPOCH_ROWS), REAL_CATALOG_OPTIONAL, check_set=False) == ()


# ---------------------------------------------------------------------------
# 6. Negative schema tests (each asserts a distinguishable violation string)
# ---------------------------------------------------------------------------

def _rows_with_first_replaced(new_first):
    return [new_first] + list(REAL_TSV_LINES[1:])


def _bad_tsv_bytes(rows, header=HEADER):
    return (header + "\n" + "\n".join(rows) + "\n").encode("utf-8")


@pytest.mark.parametrize(
    "bad_header", ["pack\tpackage", "PACK\tPACKAGE\tVERSION", "pack,package,version"]
)
def test_negative_header_mismatch(bad_header):
    violations = validate_bytes(_bad_tsv_bytes(REAL_TSV_LINES, header=bad_header), REAL_CATALOG_OPTIONAL)
    assert any("header mismatch" in v for v in violations)


def test_negative_row_with_two_fields():
    rows = _rows_with_first_replaced("office\tlibreoffice-writer")
    violations = validate_versions(rows, REAL_CATALOG_OPTIONAL)
    assert any("expected 3 tab-separated fields, got 2" in v for v in violations)


def test_negative_row_with_four_fields():
    rows = _rows_with_first_replaced("office\tlibreoffice-writer\t4:25.2.3-2+deb13u8\tamd64")
    violations = validate_versions(rows, REAL_CATALOG_OPTIONAL)
    assert any("expected 3 tab-separated fields, got 4" in v for v in violations)


def test_negative_duplicate_package_pair():
    rows = list(REAL_TSV_LINES) + ["office\tlibreoffice-writer\t9.9.9-9"]
    violations = validate_versions(rows, REAL_CATALOG_OPTIONAL)
    assert any("duplicate (pack, package) ('office', 'libreoffice-writer')" in v for v in violations)


def test_negative_core_pack_rejected():
    rows = _rows_with_first_replaced("core\tlibreoffice-writer\t4:25.2.3-2+deb13u8")
    violations = validate_versions(rows, REAL_CATALOG_OPTIONAL)
    assert any("core pack" in v for v in violations)


def test_negative_unknown_pack_rejected():
    rows = _rows_with_first_replaced("bogus\tlibreoffice-writer\t4:25.2.3-2+deb13u8")
    violations = validate_versions(rows, REAL_CATALOG_OPTIONAL)
    assert any("unknown pack 'bogus'" in v for v in violations)


@pytest.mark.parametrize("bad_version", ["1.0 beta", "1/0", "1.0_rc1"])
def test_negative_invalid_version_token(bad_version):
    rows = _rows_with_first_replaced(f"office\tlibreoffice-writer\t{bad_version}")
    violations = validate_versions(rows, REAL_CATALOG_OPTIONAL)
    assert any("invalid version token" in v for v in violations)


def test_negative_invalid_package_token():
    # Uppercase/underscore names violate ^[a-z0-9][a-z0-9+.-]*$.
    rows = _rows_with_first_replaced("office\tBad_Pkg\t4:25.2.3-2+deb13u8")
    violations = validate_versions(rows, REAL_CATALOG_OPTIONAL)
    assert any("invalid package token" in v for v in violations)


def test_negative_digit_leading_package_row_rejected_via_catalog_set():
    # Note (faithful to the installer): the token regex ^[a-z0-9][a-z0-9+.-]*$
    # itself ACCEPTS a digit-leading name like "1bad" (Debian allows digit-leading
    # package names).  Such a row is still rejected by the contract because
    # ("office", "1bad") is not in the catalog optional direct set.
    rows = _rows_with_first_replaced("office\t1bad\t4:25.2.3-2+deb13u8")
    violations = validate_versions(rows, REAL_CATALOG_OPTIONAL)
    assert _PACKAGE_RE.fullmatch("1bad") is not None
    assert any("extra (pack, name) not in catalog optional: ('office', '1bad')" in v for v in violations)
    assert any("missing (pack, name) vs catalog optional: ('office', 'libreoffice-writer')" in v for v in violations)


def test_negative_missing_final_newline():
    data = tsv_text(REAL_TSV_LINES)[:-1]
    violations = validate_bytes(data, REAL_CATALOG_OPTIONAL)
    assert any("does not end with LF" in v for v in violations)


def test_negative_carriage_return_present():
    data = tsv_text(REAL_TSV_LINES).replace(b"\n", b"\r\n")
    violations = validate_bytes(data, REAL_CATALOG_OPTIONAL)
    assert any("contains CR" in v for v in violations)


def test_negative_non_utf8_byte():
    data = tsv_text(REAL_TSV_LINES) + b"\x80"
    violations = validate_bytes(data, REAL_CATALOG_OPTIONAL)
    assert any("not strict UTF-8" in v for v in violations)


def test_negative_empty_rows_malformed():
    violations = validate_versions([""], REAL_CATALOG_OPTIONAL)
    assert any("expected 3 tab-separated fields, got 1" in v for v in violations)
    # Same through the full bytes pipeline: header present, then one empty row.
    violations2 = validate_bytes(tsv_text([""]), REAL_CATALOG_OPTIONAL)
    assert any("expected 3 tab-separated fields, got 1" in v for v in violations2)


def test_negative_empty_file():
    violations = validate_bytes(b"", REAL_CATALOG_OPTIONAL)
    assert any("does not end with LF" in v for v in violations)
    assert any("header mismatch" in v for v in violations)


# ---------------------------------------------------------------------------
# 7. Set-drift negatives
# ---------------------------------------------------------------------------

def test_drift_delete_first_office_row_reports_missing():
    rows = REAL_TSV_LINES[1:]  # drop row 1: office / libreoffice-writer
    violations = validate_versions(rows, REAL_CATALOG_OPTIONAL)
    assert any("missing (pack, name) vs catalog optional: ('office', 'libreoffice-writer')" in v for v in violations)
    assert any("row count 195 != optional set size 196" in v for v in violations)


def test_drift_extra_row_reports_duplicate_and_row_count():
    rows = list(REAL_TSV_LINES) + ["office\tlibreoffice-writer\t9.9.9-9"]
    violations = validate_versions(rows, REAL_CATALOG_OPTIONAL)
    assert any("duplicate (pack, package) ('office', 'libreoffice-writer')" in v for v in violations)
    assert any("row count 197 != optional set size 196" in v for v in violations)


def test_drift_swapped_package_name_reports_missing_and_extra():
    rows = list(REAL_TSV_LINES)
    rows[0] = "office\tlibreoffice-writerX\t4:25.2.3-2+deb13u8"
    violations = validate_versions(rows, REAL_CATALOG_OPTIONAL)
    assert any("missing (pack, name) vs catalog optional: ('office', 'libreoffice-writer')" in v for v in violations)
    assert any("extra (pack, name) not in catalog optional: ('office', 'libreoffice-writerX')" in v for v in violations)


# ---------------------------------------------------------------------------
# 8. Architecture independence
# ---------------------------------------------------------------------------

def test_no_architecture_column_and_pairs_are_package_name_keyed():
    for row in REAL_TSV_LINES:
        assert len(row.split("\t")) == 3  # no 4th architecture column
    ts_pairs = [tuple(row.split("\t")[:2]) for row in REAL_TSV_LINES]
    assert len(ts_pairs) == len(set(ts_pairs))
    mt_pairs = [(pack, package) for pack, package, _ in REAL_MANIFEST_TRIPLES]
    assert len(mt_pairs) == len(set(mt_pairs))


def test_manifest_arch_observation_embedded():
    # Observation taken from the real manifest: 159 amd64 + 37 all direct_packages.
    assert sum(REAL_MANIFEST_ARCH.values()) == 196
    assert REAL_MANIFEST_ARCH["all"] > 0
    assert REAL_MANIFEST_ARCH["amd64"] > 0
    assert sorted(REAL_MANIFEST_ARCH) == ["all", "amd64"]


# ---------------------------------------------------------------------------
# 9. Catalog totals
# ---------------------------------------------------------------------------

def test_catalog_226_total_and_core_excluded_from_tsv_and_manifest():
    assert len(REAL_CATALOG_CORE_NAMES) == 30
    assert len(REAL_CATALOG_OPTIONAL) == 196
    assert len(REAL_CATALOG_CORE_NAMES) + len(REAL_CATALOG_OPTIONAL) == 226
    core_names = set(REAL_CATALOG_CORE_NAMES)
    tsv_names = {row.split("\t")[1] for row in REAL_TSV_LINES}
    assert tsv_names.isdisjoint(core_names)
    manifest_names = {package for _, package, _ in REAL_MANIFEST_TRIPLES}
    assert manifest_names.isdisjoint(core_names)
    assert all(row.split("\t", 1)[0] != "core" for row in REAL_TSV_LINES)
    assert all(pack != "core" for pack, _, _ in REAL_MANIFEST_TRIPLES)


def test_embedded_catalog_optional_shape():
    assert len(REAL_CATALOG_OPTIONAL) == len(set(REAL_CATALOG_OPTIONAL))
    assert all(pack != "core" for pack, _ in REAL_CATALOG_OPTIONAL)
    assert set(pack for pack, _ in REAL_CATALOG_OPTIONAL) == set(REAL_PACK_COUNTS)
