#!/bin/bash
# Build in a dedicated Linux VM. Do not run on a real Herizon installation.
set -euo pipefail
if [[ $1 != --isolated ]]; then
  exec unshare --mount --net --pid --fork --kill-child --propagation private bash "$0" --isolated "$@"
fi
shift
test "$#" = 3
test "$$" = 1
test "$(id -u)" = 0
src=$(realpath -e "$(dirname "$0")")
base=$(realpath -e "$1")
build=$(realpath -e "$2")
root=$(realpath -m "$3")
[[ "$root" != / && "$base" != / && "$root" != "$base/"* && "$root" != "$build/"* && ! -e "$root" && ! -L "$3" ]]
test -e "$base/opt/herizon/li/rc_sessions.py"
test ! -e "$base/etc/herizon/installed"
test "$(tail -1 "$base/usr/sbin/policy-rc.d")" = "exit 101"
test "$(cat "$base/etc/debian_version")" = 13.8
test -e "$base/boot/initrd.img-6.12.124+deb13-amd64"
test -f "$build/build.json"
( cd "$build"; python3 -B - <<'PY'
import json,hashlib
from pathlib import Path
packages=json.loads(Path('build.json').read_bytes())['packages']
assert len(packages)==4 and set(packages)=={p.name for p in Path('.').glob('*.deb')}
for file,want in packages.items():
    with open(file,'rb') as fd:assert hashlib.file_digest(fd,'sha256').hexdigest()==want
PY
)
mkdir "$root"
cp -aT --reflink=auto "$base" "$root"
test -z "$(find "$root/tmp" -mindepth 1 -print -quit)"
for d in proc dev tmp run sys; do
  test "$(realpath -e "$root/$d")" = "$root/$d"
done
mount -t proc -o nosuid,noexec,nodev proc "$root/proc"
mount -t sysfs -o nosuid,noexec,nodev,ro sysfs "$root/sys"
mount -t tmpfs -o nosuid,noexec,mode=0755,size=4m tmpfs "$root/dev"
for spec in 'null 1 3' 'full 1 7' 'zero 1 5' 'random 1 8' 'urandom 1 9' 'tty 5 0' 'ptmx 5 2'; do
  read -r name ma mi <<<"$spec"; mknod -m 666 "$root/dev/$name" c "$ma" "$mi"
done
ln -s /proc/self/fd "$root/dev/fd"
mkdir "$root/dev/pts"
mount -t devpts devpts "$root/dev/pts" -o gid=5,mode=620
mount -t tmpfs -o mode=1777,size=2g tmpfs "$root/tmp"
mount -t tmpfs -o mode=0755,size=32m tmpfs "$root/run"
run() { chroot "$root" env -i HOME=/root PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 DEBIAN_FRONTEND=noninteractive "$@"; }
pkgs=(herizon-runtime herizon-system herizon-development-tools herizon-cybersecurity-tools)
verify_versions() {
  actual=$(run dpkg-query -W -f='${Package} ${Version} ${db:Status-Status}\n' "${pkgs[@]}")
  printf '%s\n' "$actual"
  test "$(grep -Fc " $1 installed" <<<"$actual")" = 4
}
verify_versions '1.2.4.1~rc.3-16'
mkdir "$root/tmp/debs"
mount --bind "$build" "$root/tmp/debs"
mount -o remount,ro,bind "$root/tmp/debs"
paths=()
for p in "$build"/*.deb; do
  paths+=("/tmp/debs/$(basename "$p")")
done
run dpkg --force-confdef --force-confold --install "${paths[@]}"
verify_versions '1.2.4.1~rc.4-1'
# The separate, unchanged Herizon live installer remains; only the two known
# unowned Debian Live leftovers are retired by herizon-system's postinst.
for p in usr/bin/calamares-install-debian usr/share/applications/calamares-install-debian.desktop; do
  test ! -e "$root/$p" && test ! -L "$root/$p"
done
for p in usr/local/bin/herizon-install usr/share/applications/herizon-install.desktop; do
  test -f "$root/$p" && cmp "$base/$p" "$root/$p"
done
printf '%s  %s\n' 'ad8d20733b7f6f4bb6520fa50ab453091d0be2d8f61350315e9d0d557ce3d536' "$root/usr/local/bin/herizon-install" | sha256sum -c -
test -x "$root/usr/local/bin/herizon-install"
test -x "$root/usr/bin/calamares"
test -f "$root/etc/calamares/settings.conf"
test -f "$root/usr/lib/herizon/installer-preflight"
test -f "$root/usr/lib/herizon/installer_finalize.py"
test -z "$(run dpkg --audit)"
mkdir -p "$root/tmp/empty-sources"
touch "$root/tmp/empty.list"
run apt-get -o Dir::Etc::sourcelist=/tmp/empty.list -o Dir::Etc::sourceparts=/tmp/empty-sources -o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache= check
verified=$(run dpkg --verify "${pkgs[@]}")
if [[ -n "$verified" ]]; then printf '%s\n' "$verified"; exit 1; fi
cmp "$root/etc/os-release" "$root/usr/share/herizon/os-release"
grep -Fqx 'VERSION_ID="1.2.4.1-rc.4"' "$root/etc/os-release"
for p in usr/share/keyrings/herizon-archive-keyring.asc etc/herizon/update-channel.json etc/apt/sources.list.d/herizon.sources;do
  cmp "$base/$p" "$root/$p"
done
run dpkg-query -S /opt/herizon/llama/llama-server /usr/share/man/man1/herizon.1.gz /usr/bin/herizon /opt/herizon/li/rc_documents.py
metadata=$(run dpkg-query -S '/opt/herizon/python/*.dist-info/METADATA')
test "$(grep -c '^herizon-system: /opt/herizon/python/[^/]\+\.dist-info/METADATA$' <<<"$metadata")" = 25
test "$(grep -c '^herizon-system: /opt/herizon/python/setuptools/_vendor/[^/]\+\.dist-info/METADATA$' <<<"$metadata")" = 16
for p in "$root/etc/issue" "$root/etc/motd"; do
  test -f "$p" && test ! -L "$p"
  sed -i -E 's/1\.2\.4\.1-rc\.[23]/1.2.4.1-rc.4/g' "$p"
  grep -Fq '1.2.4.1-rc.4' "$p"
done
# dpkg retains the RC3 executable bits on these unchanged conffiles.
# Use package modes on this fresh image only. Never change administrator
# preferences during a normal signed package upgrade.
python3 -IB - "$root" <<'PY'
import hashlib, os, stat, sys
from pathlib import Path
root=Path(sys.argv[1])
for suffix,sha in (
    ('sources.list.d/herizon-backports.sources','00266244c451f2ee366eac9300a0b99a61b72479dd2c956925e328ea90d4722a'),
    ('preferences.d/herizon-backports','b7756fed10a635f19aef7e91a89706313db9e007eb9c8da05bb4b53d2719fb0d'),
):
    path=root/'etc/apt'/suffix
    if path.resolve(strict=True)!=path or not path.is_file():
        raise ValueError('unexpected backports path')
    with os.fdopen(os.open(path, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as stream:
        fd=stream.fileno()
        s=os.fstat(fd)
        if not (stat.S_ISREG(s.st_mode) and stat.S_IMODE(s.st_mode) in (0o644,0o755)
                and s.st_uid==s.st_gid==0 and s.st_nlink==1
                and hashlib.file_digest(stream,'sha256').hexdigest()==sha):
            raise ValueError('unexpected backports file')
        os.fchmod(fd,0o644)
        if stat.S_IMODE(path.lstat().st_mode)!=0o644:
            raise ValueError('incorrect backports mode')
        print('Fresh image mode 0644',suffix)
PY
# Fresh installs only. These local presets are never applied to existing hosts by APT.
run systemctl --root=/ disable ssh.service ssh.socket cockpit.socket
run update-rc.d ssh disable
install -m644 "$src/nftables.conf" "$root/etc/nftables.conf"
install -Dm644 "$src/20-herizon-defaults.conf" "$root/etc/ssh/sshd_config.d/20-herizon-defaults.conf"
run systemctl --root=/ enable nftables.service
for u in ssh.service ssh.socket cockpit.socket;do
  state=$(run systemctl --root=/ is-enabled "$u" || :)
  echo "$u $state"; test "$state" = disabled
done
test "$(run systemctl --root=/ is-enabled nftables.service)" = enabled
test -z "$(find "$root"/etc/rc[2-5].d -name 'S*ssh' -print -quit)"
run nft -c -f /etc/nftables.conf
run apparmor_parser -QTK /etc/apparmor.d/herizon-llama-server
# A new D-Bus and system machine identity must be generated per boot/installation.
test ! -L "$root/etc/machine-id" && test ! -s "$root/etc/machine-id"
if [[ -f "$root/var/lib/dbus/machine-id" && ! -L "$root/var/lib/dbus/machine-id" ]]; then
  unlink "$root/var/lib/dbus/machine-id"
fi
test -z "$(find "$root/etc/ssh" -name 'ssh_host_*' -print -quit)"
test ! -e "$root/etc/herizon/installed"
test ! -e "$root/var/lib/systemd/random-seed"
test ! -e "$root/root/.bash_history"
# The frozen APT snapshot is isolated from ordinary APT list updates.
# Do not remove signed, current Debian indexes needed by the desktop.
for index in InRelease development_binary-amd64_Packages; do
  test -s "$root/usr/share/herizon/offline-apt/lists/_var_cache_herizon_app-packs_dists_trixie-herizon_$index"
done
test -s "$root/var/lib/apt/lists/deb.debian.org_debian_dists_trixie_InRelease"
test -s "$root/var/lib/apt/lists/security.debian.org_debian-security_dists_trixie-security_InRelease"
PYTHONPATH="$src" python3 -B -c 'import offline,sys,pathlib; offline.prune(pathlib.Path(sys.argv[1]))' "$root"
run python3 -I -B -c 'import sys; sys.path.insert(0,"/opt/herizon"); from li import rc_offline as r; import json; r.check(set(json.loads((r.SNAPSHOT/"inventory.json").read_bytes())["packs"]),managed=True)'
run dpkg-query -S /usr/local/bin/herizon-app-pack /opt/herizon/install_pack.py /var/cache/herizon/app-packs/app-pack-versions.tsv
verified=$(run dpkg --verify "${pkgs[@]}")
if [[ -n "$verified" ]]; then printf '%s\n' "$verified"; exit 1; fi
run dpkg-query -W -f='${Package}\t${Version}\t${Architecture}\t${db:Status-Status}\t${source:Package}\t${source:Version}\n' > "$build/installed.tsv"
echo "Verified new desktop root on Debian 13.8 with four RC4 packages."
