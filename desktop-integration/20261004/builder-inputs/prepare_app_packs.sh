#!/bin/sh
# Build-time only: downloads direct selections and their APT dependency closure.
set -eu

if [ "${HERIZON_APP_PACKS_IMAGE_BUILD:-}" != "1" ]; then
    echo "refusing to alter APT metadata outside the isolated image build" >&2
    exit 2
fi
if [ "$(id -u)" -ne 0 ]; then
    echo "run inside the isolated image build as root" >&2
    exit 2
fi

catalog=${1:-/opt/herizon/app-packs/catalog.json}
cache_root=${2:-/var/cache/herizon/app-packs}
python3 - "$catalog" <<'PY'
import json, pathlib, re, sys
catalog = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
entries = catalog.get("entries", [])
assert len(entries) == 200 and catalog.get("selection_count") == 200
assert len({e.get("name") for e in entries}) == 200
assert all(re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", e["name"]) for e in entries)
for pack in catalog["packs"]:
    if pack != "core":
        assert any(e["pack"] == pack for e in entries), f"empty pack: {pack}"
PY

mkdir -p "$cache_root"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
cat >"$tmp/sources.list" <<'EOF'
deb https://deb.debian.org/debian trixie main
deb https://security.debian.org/debian-security trixie-security main
EOF
apt_opts="-o Dir::Etc::sourcelist=$tmp/sources.list -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0"
# This fixed repository list bypasses host-configured PPAs, forks, and extra feeds.
apt-get $apt_opts update

python3 - "$catalog" "$cache_root" "$tmp/sources.list" <<'PY'
import json, pathlib, subprocess, sys
catalog = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
root = pathlib.Path(sys.argv[2])
for pack in catalog["packs"]:
    if pack == "core":
        continue
    direct = [entry["name"] for entry in catalog["entries"] if entry["pack"] == pack]
    target = root / pack
    target.mkdir(parents=True, exist_ok=True)
    cmd = ["apt-get", "--download-only", "--yes", "--no-install-recommends",
           "-o", "Dir::Etc::sourcelist=" + sys.argv[3],
           "-o", "Dir::Etc::sourceparts=-",
           "-o", f"Dir::Cache::archives={target}/",
           "install", *direct]
    subprocess.run(cmd, check=True)
PY

echo "Optional pack dependency archives prepared at $cache_root (no packages installed)."
