#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" != inside ]]; then
  exec unshare -mn --propagation private bash "$0" inside
fi
B=/mnt/d/Herizon-RC2-20261220
R=$B/review17r11
S=$B/review15
F=Herizon-Linux-by-JE-Horizon-1.2.4.1-rc.2-amd64.iso
lab=/root/herizon-upgrade17r11
image=$lab/image
root=$image/root
lower=/root/herizon-upgrade17r9/image/upper:/root/herizon-upgrade17r8/image/upper:/root/herizon-upgrade17r7/image/upper:/root/herizon-upgrade17/image/upper:/root/herizon-upgrade16r5/image/upper:/root/herizon-upgrade16/image/upper:/root/herizon-upgrade15/image/upper:/root/rc2-1220/review11-upper:/root/herizon-upgrade10/native/upper:/root/herizon-upgrade10/rc1-root
test -f "$image/ready"
test -f "$R/assistant-ready-11.sha256"
test ! -e "$R/$F" && test ! -e "$R/$F.part"
test ! -e "$R/build-scratch-11"
mkdir "$R/build-scratch-11"
work=$R/build-scratch-11
mount -t overlay overlay -o lowerdir="$lower",upperdir="$image/upper",workdir="$image/work" "$root"
trap 'umount "$work/after" "$work/before" "$root" 2>/dev/null || :' EXIT
test ! -e "$root/etc/herizon/installed"
test ! -e "$root/home/qa-review17r11"
test ! -e "$root/tmp/upgrade.list"
test "$(stat -c '%u:%g:%a' "$root")" = 0:0:755

# Check the unchanged optical input before reading it into the remaster.
release_fpr=E7C4E1E6E2F7CB1618C5D067215F2D49752814B2
gpg --batch --show-keys --with-colons "$S/signed/herizon-release-key.asc" |
  awk -F: '$1=="fpr" {print $10; exit}' | grep -Fx "$release_fpr"
gpg --batch --dearmor < "$S/signed/herizon-release-key.asc" > "$work/release.gpg"
gpgv --keyring "$work/release.gpg" "$S/signed/SHA256SUMS.asc" "$S/signed/SHA256SUMS"
(cd "$S" && sha256sum -c signed/SHA256SUMS)
sed -E 's@  (core|front|voice|noca)-input/@  @' "$R/assistant-ready-11.sha256" > "$work/root-inputs.sha256"
(cd "$root" && sha256sum -c "$work/root-inputs.sha256")

# Large build artifacts stay on D: rather than growing the WSL VHDX on E:.
scratch=$(mktemp -d /mnt/d/Herizon-RC2-20261220/review17r11/squashfs.XXXXXX)
mount -t tmpfs -o size=7G tmpfs "$scratch"
mksquashfs "$root" "$scratch/root.squashfs" -comp zstd -Xcompression-level 7 -b 1048576 \
  -processors 3 -mem 320M -noappend -no-progress
xorriso -abort_on FAILURE -file_size_limit 16g -- -indev "$S/$F" -outdev "$R/$F.part" \
  -stdio_sync end -boot_image any replay -map "$scratch/root.squashfs" /live/filesystem.squashfs -commit
rm -- "$scratch/root.squashfs"
umount "$scratch"
rmdir -- "$scratch"
mkdir "$work"/{before,after}
umount "$root"
trap - EXIT
exec bash "$R/finish-iso-11.sh" inside

