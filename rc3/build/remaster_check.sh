#!/bin/bash
set -euo pipefail
trap 'echo "FAIL_CHECK line $LINENO status $?"' ERR
cd /image
mkdir -p /after /sq
mountpoint -q /after || mount -o loop,ro /new.iso /after
mountpoint -q /sq || mount -o loop,ro /after/live/filesystem.squashfs /sq
(cd /sq && sha256sum -c /payload/ready.sha256)
cmp root/var/lib/dpkg/status /sq/var/lib/dpkg/status
for pkg in herizon-runtime herizon-system herizon-development-tools herizon-cybersecurity-tools; do
  test "$(chroot /sq dpkg-query -W -f='${Version} ${db:Status-Status}' "$pkg")" = "1.2.4.1~rc.3-16 installed"
  cmp root/var/lib/dpkg/info/$pkg.md5sums /sq/var/lib/dpkg/info/$pkg.md5sums
done
test ! -e /sq/opt/herizon/noca
test -x /sq/usr/lib/herizon/installer-efi-fallback
grep -Fx 'installEFIFallback: false' /sq/etc/calamares/modules/bootloader.conf
grep -F 'shellprocess@herizon_fallback' /sq/etc/calamares/settings.conf
test -s /sq/etc/calamares/modules/herizon_fallback.conf
for file in /usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed /usr/lib/shim/{shim,mm}x64.efi.signed; do
  cmp "/base$file" "/sq$file"
done
echo EFI_FALLBACK_INPUTS_OK
chroot /sq cat /etc/os-release | grep -Fx 'VERSION_ID="1.2.4.1-rc.3"'
grep -F '"version": "1.2.4.1-rc.3"' /sq/opt/herizon/runtime-version.json
cmp /disc/boot/grub/grub.cfg /after/boot/grub/grub.cfg
cmp /disc/isolinux/isolinux.cfg /after/isolinux/isolinux.cfg
diff -qr -x filesystem.squashfs -x boot.cat /disc /after
cmp /disc/isolinux/boot.cat /after/isolinux/boot.cat
xorriso -indev /new.iso -report_el_torito plain -report_system_area plain >/firmware.log 2>&1
grep -E 'El Torito boot img|System area summary|GPT partition path|Volume id' /firmware.log
grep -Eq 'El Torito boot img : +1 +BIOS +y' /firmware.log
grep -Eq 'El Torito boot img : +2 +UEFI +y' /firmware.log
echo "ISO_SIZE=$(stat -c %s /new.iso)"
sha256sum /new.iso
test "$(blockdev --getsize64 /dev/vdd)" = 9663676416
test "$(stat -c %s /new.iso)" -lt 9663676416
dd if=/new.iso of=/dev/vdd bs=4M conv=fsync
sync
echo PRIVATE_RC3_16_EXPORT_COMPLETE
poweroff -f
