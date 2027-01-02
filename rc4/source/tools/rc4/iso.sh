#!/bin/bash
# Remaster the authenticated RC3 isohybrid with the installed RC4 root and kernel.
set -euo pipefail
test "$#" -eq 3
iso=$(realpath -e "$1")
root=$(realpath -e "$2")
out=$(realpath -m "$3")
[[ "$root" != / && "$out" != / && "$out" != "$root/"* && ! -e "$out" && ! -L "$3" ]]
test "$(id -u)" = 0
echo "f0b8a780648c6b84bc1b1a38cb91a20a71d09a67ac73175f2f791df9d29095f5  $iso" | sha256sum -c -
k=6.12.124+deb13-amd64
v=1.2.4.1-rc.4
test -e "$root/boot/vmlinuz-$k" && test -e "$root/boot/initrd.img-$k"
test ! -e "$root/etc/herizon/installed"
test -z "$(find "$root/tmp" -mindepth 1 -print -quit)"
test ! -s "$root/etc/machine-id"
grep -Fqx "VERSION_ID=\"$v\"" "$root/etc/os-release"
test -z "$(findmnt -rn -o TARGET | grep -F -- "$root/" || :)"
mkdir "$out"
cd "$out"
new=Herizon-Linux-by-JE-Horizon-$v-amd64.iso
xorriso -abort_on FAILURE -osirrox on -indev "$iso" -extract /boot/grub/grub.cfg grub.cfg -extract /isolinux/isolinux.cfg isolinux.cfg -end
for cfg in grub.cfg isolinux.cfg; do
  grep -Fq 1.2.4.1-rc.3 "$cfg"
  chmod 644 "$cfg"
  sed -i 's/1\.2\.4\.1-rc\.3/1.2.4.1-rc.4/g' "$cfg"
  grep -Fq "$v" "$cfg"
  grep -Fq 'herizon.verify=1' "$cfg"
done
mksquashfs "$root" filesystem.squashfs -comp zstd -Xcompression-level 7 -b 1048576 -processors 3 -mem 480M -noappend -no-progress -exit-on-error -mkfs-time 1798848000
unsquashfs -cat filesystem.squashfs etc/os-release | cmp - "$root/etc/os-release"
touch -d @1798848000 filesystem.squashfs grub.cfg isolinux.cfg
xorriso -abort_on FAILURE -file_size_limit 16g -- -indev "$iso" -outdev "$new" -boot_image any replay \
 -map filesystem.squashfs /live/filesystem.squashfs \
 -map "$root/boot/vmlinuz-$k" /live/vmlinuz \
 -map "$root/boot/initrd.img-$k" /live/initrd.img \
 -map grub.cfg /boot/grub/grub.cfg -map isolinux.cfg /isolinux/isolinux.cfg \
 -volume_date uuid 2027010200000000 -commit -end
xorriso -indev "$new" -report_el_torito plain -report_system_area plain -end > boot.txt 2>&1
grep 'BIOS  y' boot.txt
grep 'UEFI  y' boot.txt
grep -F 'MBR isohybrid' boot.txt
xorriso -abort_on FAILURE -osirrox on -indev "$new" -extract /live readback -end
cmp readback/vmlinuz "$root/boot/vmlinuz-$k"
cmp readback/initrd.img "$root/boot/initrd.img-$k"
cmp readback/filesystem.squashfs filesystem.squashfs
for layer in readback/zz-*.squashfs;do
  echo "ffd95a702fdbc1cc11a627c61eff88a781a4309875a642ee7090effc40e88224  $layer" | sha256sum -c -
done
stat -c '%n %s' "$new" filesystem.squashfs
sha256sum "$new" filesystem.squashfs readback/{vmlinuz,initrd.img} | tee media.sha256
