#!/bin/bash
# Task-owned VirtualBox fallback when the Docker engine cannot answer.
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 ]] || exit 2
[[ $(systemd-detect-virt) == oracle ]] || { echo 'Not a VirtualBox guest'; exit 2; }
[[ $(lsblk -dn -o SERIAL /dev/sda) == VB1492fc1e-8ce0d12c ]] || { echo 'Unexpected virtual disk identity'; exit 2; }
[[ $(blockdev --getsize64 /dev/sda) == 85899345920 ]] || { echo 'Unexpected disk size'; exit 2; }
[[ $(lsblk -nr -o TYPE /dev/sda | wc -l) == 1 ]] || { echo 'Disk has existing partitions'; exit 2; }
! blkid /dev/sda || { echo 'Disk already contains a filesystem'; exit 2; }
[[ ! -e /workspace ]] || { echo 'Workspace already exists'; exit 2; }
mkfs.ext4 -F -L HERIZON_BUILD /dev/sda
mkdir /workspace
mount /dev/sda /workspace
unsquashfs -processors 4 -d /workspace/root /run/live/medium/live/filesystem.squashfs
for directory in dev proc sys; do
    mount --rbind "/$directory" "/workspace/root/$directory"
    mount --make-rslave "/workspace/root/$directory"
done
printf 'nameserver 10.0.2.3\n' > /workspace/root/etc/resolv.conf
mkdir -p /workspace/root/output /workspace/root/build
chroot /workspace/root apt-get update --error-on=any
chroot /workspace/root env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends calamares calamares-settings-debian apt-utils mate-polkit
chroot /workspace/root dpkg-query -L calamares > /workspace/root/output/calamares-files.txt
tar -czf /workspace/root/output/debian-calamares-reference.tar.gz -C /workspace/root etc/calamares usr/share/calamares
python3 -m http.server 8080 --bind 0.0.0.0 --directory /workspace/root/output >/workspace/artifact-server.log 2>&1 &
echo "HERIZON_BUILDER_READY: source ISO extracted to the newly created 80GiB virtual disk"
