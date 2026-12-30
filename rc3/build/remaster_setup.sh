#!/bin/bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/bin:/sbin
trap 'echo "FAIL_RC3 line $LINENO status $?"' ERR
modprobe overlay
modprobe squashfs
modprobe loop
test "$(blockdev --getro /dev/vdb)" = 1
mkdir /disc /base
test "$(blockdev --getro /dev/vdc)" = 1
test "$(blockdev --getsize64 /dev/vdd)" = 9663676416
mount -t iso9660 -o ro /dev/vdc /disc
mount -o loop,ro /disc/live/filesystem.squashfs /base
test ! -e /base/opt/herizon/noca
echo 'READONLY_SOURCE_OK'
bash /payload/install.sh image >/install.log 2>&1 || { tail -45 /install.log; echo FAIL_INSTALL; exit 1; }
tail -8 /install.log
test -f /image/ready
cd /image
mount -t overlay overlay -o lowerdir=/base,upperdir=/image/upper,workdir=/image/work root
test ! -e root/opt/herizon/noca
mksquashfs root /new.sq -comp zstd -Xcompression-level 7 -b 1048576 -processors 2 -mem 320M -noappend -no-progress
echo SQUASH_READY
xorriso -abort_on FAILURE -file_size_limit 16g -- -indev stdio:/dev/vdc -outdev /new.iso -stdio_sync end -boot_image any replay -map /new.sq /live/filesystem.squashfs -commit
bash /payload/check.sh
