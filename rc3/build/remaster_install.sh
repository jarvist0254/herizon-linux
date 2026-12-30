#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" != inside ]]; then
  exec unshare -mnp --fork --kill-child --propagation private bash "$0" inside "$@"
fi
base=/base
out=/image
lower=/base
repo=/repo
old=1.2.4.1~rc.3-5
new=1.2.4.1~rc.3-16
pkgs=(herizon-runtime herizon-system herizon-development-tools herizon-cybersecurity-tools)
mkdir -p "$out"/{upper,work,root}
root=$out/root
mount -t overlay overlay -o lowerdir="$lower",upperdir="$out/upper",workdir="$out/work" "$root"
trap 'umount "$root/tmp/local-repo" 2>/dev/null || :; umount "$root/tmp" "$root/run" "$root/proc" "$root/dev" 2>/dev/null || :; umount "$root"' EXIT
mount -t proc proc "$root/proc"
mount -t tmpfs -o mode=0755,nosuid,noexec,size=1m tmpfs "$root/dev"
mknod -m 666 "$root/dev/null" c 1 3
mknod -m 666 "$root/dev/zero" c 1 5
mknod -m 666 "$root/dev/random" c 1 8
mknod -m 666 "$root/dev/urandom" c 1 9
ln -s /proc/self/fd "$root/dev/fd"
mount -t tmpfs -o mode=1777,size=1152m tmpfs "$root/tmp"
mount -t tmpfs -o mode=0755,size=32m tmpfs "$root/run"
mkdir "$root/tmp/local-repo"
mount --bind "$repo" "$root/tmp/local-repo"
mount -o remount,ro,bind "$root/tmp/local-repo"
inroot() {
  chroot "$root" env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 DEBIAN_FRONTEND=noninteractive "$@"
}
versions() {
  got=$(inroot dpkg-query -W -f='${Package} ${Version} ${db:Status-Status}\n' "${pkgs[@]}")
  printf '%s\n' "$got"
  test "$(grep -Fc " $1 installed" <<< "$got")" = 4
}
versions "$old"
key=/usr/share/keyrings/herizon-archive-keyring.asc
cmp "$root$key" "$base$key"
(cd "$repo" && sha256sum --strict -c /payload/packages.sha256)
debs=("$repo"/*.deb)
test "${#debs[@]}" = 4
opts=(--force-confdef --force-confold)
for doc in herizon herizon-core herizon-system herizon-development-tools herizon-cybersecurity-tools; do
  opts+=("--path-include=/usr/share/doc/$doc" "--path-include=/usr/share/doc/$doc/*")
done
paths=()
for file in "${debs[@]}"; do
  test "$(dpkg-deb -f "$file" Version)" = "$new"
  paths+=("/tmp/local-repo/$(basename "$file")")
done
inroot dpkg "${opts[@]}" --install "${paths[@]}"
versions "$new"
test -z "$(inroot dpkg --audit)"
inroot apt-get -o Dir::Etc::sourcelist=/dev/null -o Dir::Etc::sourceparts=- \
  -o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache= check
cmp "$root$key" "$base$key"
cmp "$root/etc/herizon/update-channel.json" "$base/etc/herizon/update-channel.json"
cmp "$root/etc/apt/sources.list.d/herizon.sources" "$base/etc/apt/sources.list.d/herizon.sources"
inroot cat /etc/os-release | grep -Fqx 'VERSION_ID="1.2.4.1-rc.3"'
grep -Fq '"version": "1.2.4.1-rc.3"' "$root/opt/herizon/runtime-version.json"
cp /payload/ready.sha256 "$root/tmp/installed-ready.sha256"
(cd "$root" && sha256sum -c tmp/installed-ready.sha256)
test "$(inroot dpkg-query -S /opt/herizon/li/rc_noca.py)" = 'herizon-runtime: /opt/herizon/li/rc_noca.py'
test "$(inroot dpkg-query -S /usr/bin/herizon)" = 'herizon-system: /usr/bin/herizon'
test "$(inroot dpkg-query -S /usr/local/bin/herizon)" = 'herizon-system: /usr/local/bin/herizon'
test "$(inroot dpkg-query -S /usr/share/man/man1/herizon.1.gz)" = 'herizon-system: /usr/share/man/man1/herizon.1.gz'
test "$(stat -c '%a %u:%g' "$root/usr/bin/herizon")" = '755 0:0'
test "$(stat -c '%a %u:%g' "$root/usr/local/bin/herizon")" = '755 0:0'
test "$(inroot dpkg-query -S /opt/herizon/li/desktop_bubble.py)" = 'herizon-runtime: /opt/herizon/li/desktop_bubble.py'
SYSTEMD_LOG_LEVEL=debug systemd-analyze --root "$root" --generators=no --man=no \
  verify sysinit.target sockets.target lightdm.service > "$root/tmp/systemd.log" 2>&1
grep -F 'Installed new job herizon-qemu-svga.service/start' "$root/tmp/systemd.log"
grep -F 'Installed new job herizon-owner-check.socket/start' "$root/tmp/systemd.log"
grep -F 'BindReadOnlyPaths: -/run/herizon-svga/fb.conf:/etc/X11/xorg.conf.d/95-herizon-svga.conf' "$root/tmp/systemd.log"
cmp "$root/etc/issue" /base/etc/issue
cmp "$root/etc/motd" /base/etc/motd
test ! -e "$root/etc/herizon/installed"
verified=$(inroot dpkg --verify "${pkgs[@]}")
if [[ -n "$verified" ]]; then
  printf '%s\n' "$verified"
  exit 1
fi
touch "$out/ready"
echo "Verified private packages $old to $new in $out"
