#!/bin/bash
set -euo pipefail
if [[ $# == 0 ]];then
  exec unshare --mount --pid --fork --kill-child --propagation private bash "$0" --private
fi
test "$#" = 1 && test "$1" = --private && test "$$" = 1 && test "$(id -u)" = 0
lab=$(pwd -P)
test "$lab" != /
work=$lab/upstream
test ! -L "$work" && test ! -e "$work"
test ! -L base && test "$(realpath -e base)" = "$lab/base"
test -f base/opt/herizon/li/rc_sessions.py && test ! -e base/etc/herizon/installed
test "$(tail -n1 base/usr/sbin/policy-rc.d)" = 'exit 101'
test "$(grep '^deb ' base/etc/apt/sources.list.d/herizon-desktop.list)" = 'deb https://deb.debian.org/debian trixie main non-free-firmware
deb https://security.debian.org/debian-security trixie-security main'
cp -a --reflink=auto base "$work"
for child in dev proc sys run tmp etc/resolv.conf;do
  test "$(realpath -e "$work/$child")" = "$work/$child"
done
mount -t proc -o nosuid,noexec,nodev proc "$work/proc"
mount -t sysfs -o nosuid,noexec,nodev,ro sysfs "$work/sys"
mount -t tmpfs -o nosuid,noexec,mode=0755,size=4m tmpfs "$work/dev"
for spec in 'null 1 3' 'zero 1 5' 'random 1 8' 'urandom 1 9' 'tty 5 0' 'ptmx 5 2'; do
  read -r name ma mi <<<"$spec"; mknod -m 666 "$work/dev/$name" c "$ma" "$mi"
done
ln -s /proc/self/fd "$work/dev/fd"
mkdir "$work/dev/pts"
mount -t devpts devpts "$work/dev/pts" -o gid=5,mode=620
mount -t tmpfs -o mode=1777,size=2g tmpfs "$work/tmp"
mount -t tmpfs -o mode=0755,size=32m tmpfs "$work/run"
cp -L /etc/resolv.conf "$work/run/resolv.conf"
mount --bind "$work/run/resolv.conf" "$work/etc/resolv.conf"
run() { chroot "$work" env -i HOME=/root PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 DEBIAN_FRONTEND=noninteractive "$@"; }
aptup() { run apt-get -o Dir::Etc::sourcelist=sources.list.d/herizon-desktop.list -o Dir::Etc::sourceparts=- -o Acquire::Retries=1 -o APT::Update::Error-Mode=any -o Acquire::AllowInsecureRepositories=false -o DPkg::Options::=--force-confdef -o DPkg::Options::=--force-confold --no-remove "$@"; }
aptup update
aptup -s --with-new-pkgs upgrade > debian-plan.txt
aptup -y --with-new-pkgs upgrade
aptup -y --no-install-recommends install nftables
test -z "$(run dpkg --audit)"
aptup check
run dpkg-query -W -f='${Package}\t${Version}\n' > debian-installed.tsv
test "$(cat "$work/etc/debian_version")" = 13.8
test -s "$work/boot/initrd.img-6.12.124+deb13-amd64"
