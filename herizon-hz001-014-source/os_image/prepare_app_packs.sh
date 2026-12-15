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
mkdir -p "$cache_root"
if [ -L "$cache_root" ] || [ ! -d "$cache_root" ]; then
    echo "refusing unsafe app-pack cache root" >&2
    exit 2
fi
python3 - "$catalog" "$cache_root" <<'PY'
import json, os, pathlib, re, stat, sys

catalog = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
entries = catalog.get("entries")
packs = catalog.get("packs")
count = catalog.get("selection_count")
slug = re.compile(r"[a-z0-9][a-z0-9+.-]*\Z")
if not isinstance(packs, dict) or "core" not in packs:
    raise ValueError("catalog packs must be a mapping containing core")
if type(count) is not int or not isinstance(entries, list) or not 1 <= count <= 512 or len(entries) != count:
    raise ValueError("catalog selection count does not match a bounded entries list")
for pack in packs:
    if not isinstance(pack, str) or not slug.fullmatch(pack):
        raise ValueError("unsafe app-pack identifier")
if len({entry.get("name") for entry in entries if isinstance(entry, dict)}) != len(entries):
    raise ValueError("catalog package selections must have unique names")
for entry in entries:
    if not isinstance(entry, dict):
        raise ValueError("catalog entries must be objects")
    name, pack = entry.get("name"), entry.get("pack")
    if not isinstance(name, str) or not slug.fullmatch(name):
        raise ValueError("invalid Debian package identifier")
    if not isinstance(pack, str) or pack not in packs:
        raise ValueError("unknown pack assignment in catalog entry")
    if type(entry.get("core")) is not bool or entry["core"] != (pack == "core"):
        raise ValueError("catalog entry core flag does not match its pack")
for pack in packs:
    if pack != "core" and not any(entry["pack"] == pack for entry in entries):
        raise ValueError("empty optional app pack: " + pack)

root_input = pathlib.Path(sys.argv[2])
if root_input.is_symlink():
    raise ValueError("app-pack cache root cannot be a symlink")
root = root_input.resolve(strict=True)
root_stat = root.stat()
if not stat.S_ISDIR(root_stat.st_mode) or root_stat.st_uid != os.geteuid():
    raise ValueError("app-pack cache root must be an owned directory")
for pack in packs:
    if pack == "core":
        continue
    target = root / pack
    resolved = target.resolve(strict=False)
    if resolved.parent != root or resolved.name != pack:
        raise ValueError("app-pack target is not a direct child of the cache root: " + pack)
    try:
        target_stat = target.lstat()
    except FileNotFoundError:
        continue
    if (stat.S_ISLNK(target_stat.st_mode) or not stat.S_ISDIR(target_stat.st_mode)
            or target_stat.st_uid != os.geteuid()):
        raise ValueError("app-pack cache target is not a real directory: " + pack)
    if target.resolve(strict=True) != root / pack:
        raise ValueError("app-pack cache target resolves outside the cache root: " + pack)
    for old in target.glob("*.deb"):
        old_stat = old.lstat()
        if stat.S_ISLNK(old_stat.st_mode) or not stat.S_ISREG(old_stat.st_mode):
            raise ValueError("app-pack cache contains an unsafe archive entry: " + old.name)

manifest = root / "app-pack-versions.tsv"
try:
    manifest_stat = manifest.lstat()
except FileNotFoundError:
    pass
else:
    if (stat.S_ISLNK(manifest_stat.st_mode) or not stat.S_ISREG(manifest_stat.st_mode)
            or manifest_stat.st_nlink != 1 or manifest_stat.st_uid != os.geteuid()):
        raise ValueError("app-pack version manifest must be a singly-linked regular file")
PY
tmp=$(mktemp -d "$cache_root/.prepare.XXXXXX")
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
mkdir -p "$tmp/plan-archives" "$tmp/archives"
: > "$tmp/status"
: > "$tmp/extended_states"
cat >"$tmp/sources.list" <<'EOF'
deb https://deb.debian.org/debian trixie main
deb https://security.debian.org/debian-security trixie-security main
deb https://deb.debian.org/debian trixie-backports main
EOF
apt_opts="-o Dir::Etc::sourcelist=$tmp/sources.list -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0"
# This fixed repository list bypasses host-configured PPAs, forks, and extra feeds.
apt-get $apt_opts update --error-on=any

python3 - "$catalog" "$cache_root" "$tmp/sources.list" "$tmp" <<'PY'
import json, os, pathlib, re, shlex, stat, subprocess, sys, tempfile
catalog = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
root = pathlib.Path(sys.argv[2]).resolve(strict=True)
sources = sys.argv[3]
temporary = pathlib.Path(sys.argv[4])
status = temporary / "status"
extended_states = temporary / "extended_states"
archives = temporary / "archives"
versions = []
optional_packs = []
closures = {}
for pack in catalog["packs"]:
    if pack == "core":
        continue
    direct = [entry["name"] for entry in catalog["entries"] if entry["pack"] == pack]
    optional_packs.append((pack, direct))
    apt_base = ["apt-get", "--yes", "--no-install-recommends",
           "-o", "Dir::Etc::sourcelist=" + sources,
           "-o", "Dir::Etc::sourceparts=-",
           "-o", "Dir::State::status=" + str(status),
           "-o", "Dir::State::extended_states=" + str(extended_states)]
    uri_plan = subprocess.check_output(
        apt_base + ["--print-uris", "-o", "Dir::Cache::archives=" + str(temporary / "plan-archives") + "/",
                    "install", *direct], text=True)
    pack_archives = set()
    for line in uri_plan.splitlines():
        line = line.strip()
        if not line.startswith("'"):
            continue
        fields = shlex.split(line)
        if (len(fields) not in (3, 4) or not fields[1].endswith(".deb")
                or not re.fullmatch(r"[0-9]+", fields[2]) or int(fields[2]) <= 0
                or (len(fields) == 4 and not re.fullmatch(r"(?:[A-Za-z][A-Za-z0-9_-]*:)?[0-9A-Fa-f]+", fields[3]))):
            raise RuntimeError("APT returned a malformed archive URI row for " + pack)
        filename = fields[1]
        if pathlib.PurePosixPath(filename).name != filename or "\\" in filename:
            raise RuntimeError("APT returned an unsafe archive filename for " + pack)
        pack_archives.add(filename)
    if not pack_archives:
        raise RuntimeError("APT returned no archive closure for optional pack " + pack)
    closures[pack] = pack_archives
    cmd = apt_base + ["--download-only", "-o", f"Dir::Cache::archives={archives}/",
                      "install", *direct]
    subprocess.run(cmd, check=True)
    for name in direct:
        policy = subprocess.check_output([
            'apt-cache', '-o', 'Dir::Etc::sourcelist=' + sources,
            '-o', 'Dir::Etc::sourceparts=-',
            '-o', 'Dir::State::status=' + str(status),
            '-o', 'Dir::State::extended_states=' + str(extended_states),
            'policy', name], text=True)
        candidate = next((line.split(':', 1)[1].strip() for line in policy.splitlines() if line.strip().startswith('Candidate:')), '(none)')
        if candidate == '(none)':
            raise RuntimeError('Missing package candidate: ' + name)
        versions.append(f'{pack}\t{name}\t{candidate}\n')

# Resolve each pack against an empty dpkg status database so dependencies
# installed only in the live/builder environment are included in its offline
# cache. Keep one shared build archive store, then hardlink each pack's exact
# APT URI closure into that pack's runtime cache.
archive_files = sorted(archives.glob("*.deb"))
if not archive_files:
    raise RuntimeError("APT produced no package archives for optional packs")
if any(path.is_symlink() or not path.is_file() for path in archive_files):
    raise RuntimeError("APT archive cache contains a non-regular entry")
archives_by_name = {path.name: path for path in archive_files}
for pack, _direct in optional_packs:
    missing = sorted(closures[pack] - archives_by_name.keys())
    if missing:
        raise RuntimeError("APT archive closure incomplete for " + pack + ": " + ", ".join(missing))

def control_fields(path):
    output = subprocess.check_output(['dpkg-deb', '--field', str(path)], text=True)
    fields = {}
    for line in output.splitlines():
        if not line or line[0].isspace():
            continue
        key, separator, value = line.partition(':')
        if separator and key.lower() in {'package', 'version', 'architecture'}:
            key = key.lower()
            if key in fields:
                raise RuntimeError('duplicate control field in archive: ' + path.name)
            fields[key] = value.strip()
    if set(fields) != {'package', 'version', 'architecture'}:
        raise RuntimeError('direct package archive has incomplete control metadata: ' + path.name)
    return fields

native_arch = subprocess.check_output(['dpkg', '--print-architecture'], text=True).strip()
if not native_arch or '/' in native_arch or '\\' in native_arch:
    raise RuntimeError('dpkg returned an invalid native architecture')
for row in versions:
    pack, package, candidate = row.rstrip('\n').split('\t')
    candidates = [archives_by_name[name] for name in closures[pack]
                  if name.startswith(package + '_')]
    if not candidates:
        raise RuntimeError('direct package archive missing for ' + package)
    package_archives = [control_fields(path) for path in candidates]
    native = [fields for fields in package_archives
              if fields['package'] == package and fields['architecture'] in {'all', native_arch}]
    if len(native) != 1 or native[0]['version'] != candidate:
        raise RuntimeError('direct archive for ' + package + ' does not match APT candidate ' + candidate)

for pack, _direct in optional_packs:
    target = root / pack
    target.mkdir(exist_ok=True)
    for old in target.glob("*.deb"):
        if old.is_symlink() or not old.is_file():
            raise RuntimeError("optional pack cache has unsafe existing archive: " + old.name)
        old.unlink()
    for filename in sorted(closures[pack]):
        (target / filename).hardlink_to(archives_by_name[filename])
    print(f"prepared {pack}: {len(closures[pack])} archives (shared hardlink closure)")

manifest = root / 'app-pack-versions.tsv'
try:
    current = manifest.lstat()
except FileNotFoundError:
    current = None
if current is not None and (stat.S_ISLNK(current.st_mode) or not stat.S_ISREG(current.st_mode)
                            or current.st_nlink != 1 or current.st_uid != os.geteuid()):
    raise RuntimeError('app-pack version manifest changed to an unsafe object during preparation')
fd, temporary_manifest = tempfile.mkstemp(prefix='.app-pack-versions.', dir=root)
try:
    with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write('pack\tpackage\tversion\n' + ''.join(versions))
        stream.flush()
        os.fsync(stream.fileno())
    temporary_stat = pathlib.Path(temporary_manifest).lstat()
    if not stat.S_ISREG(temporary_stat.st_mode) or temporary_stat.st_nlink != 1 or temporary_stat.st_uid != os.geteuid():
        raise RuntimeError('temporary app-pack manifest is not an owned regular file')
    os.replace(temporary_manifest, manifest)
finally:
    try:
        pathlib.Path(temporary_manifest).unlink()
    except FileNotFoundError:
        pass
PY

echo "Optional pack dependency archives prepared at $cache_root (no packages installed)."
