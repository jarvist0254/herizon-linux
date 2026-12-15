#!/usr/bin/env bash
set -euo pipefail

echo "================================================================================"
echo "  Herizon OS 1.0 — Bootable Live ISO Build Pipeline"
echo "  Upstream Base: Debian GNU/Linux 13 (trixie)"
echo "  Product Track: Pure Herizon AI-Native Operating Environment"
echo "================================================================================"

WORKSPACE="/workspace"
SRC_REPO="$WORKSPACE/herizon-hz001-014-source"
OUTPUT_DIR="/output"
BUILD_DIR="/build"
ISO_ROOT="/iso_root"

mkdir -p "$OUTPUT_DIR"
rm -rf "$ISO_ROOT"
mkdir -p "$ISO_ROOT/live" "$ISO_ROOT/isolinux" "$ISO_ROOT/boot/grub" "$ISO_ROOT/EFI/BOOT"

echo "[1/8] Configuring Herizon OS identity, hostname, and release metadata..."
cat <<'EOF' > /etc/os-release
NAME="Herizon OS"
PRETTY_NAME="Herizon OS 1.0 (Pure Herizon / AI-Native)"
ID=herizon
ID_LIKE=debian
VERSION="1.0"
VERSION_ID="1.0"
VERSION_CODENAME="trixie"
HOME_URL="https://je-horizon.local"
SUPPORT_URL="https://je-horizon.local/support"
BUG_REPORT_URL="https://je-horizon.local/bugs"
EOF

echo "herizon-os" > /etc/hostname

cat <<'EOF' > /etc/hosts
127.0.0.1   localhost
127.0.1.1   herizon-os
::1         localhost ip6-localhost ip6-loopback
EOF

cat <<'EOF' > /etc/issue
================================================================================
  _    _  ______  _____   _____  ______  ____   _   _    ____    _____ 
 | |  | ||  ____||  __ \ |_   _||___  / / __ \ | \ | |  / __ \  / ____|
 | |__| || |__   | |__) |  | |     / / | |  | ||  \| | | |  | || (___  
 |  __  ||  __|  |  _  /   | |    / /  | |  | || . ` | | |  | | \___ \ 
 | |  | || |____ | | \ \  _| |_  / /__ | |__| || |\  | | |__| | ____) |
 |_|  |_||______||_|  \_\|_____|/_____| \____/ |_| \_|  \____/ |_____/ 
                                                                       
        AI-Native Personal Computer Operating Environment v1.0
             Pure Herizon Distribution (Debian 13 Trixie Base)
================================================================================
  * Type 'herizon' or 'herizon status' for system & passport facts.
  * Type 'herizon intent <query>' to run the Intent Shell.
  * Type 'herizon error <code>' for plain-English error explanation.
  * Type 'herizon test' to execute offline self-tests.
================================================================================
\n \l

EOF

cp /etc/issue /etc/issue.net
cp /etc/issue /etc/motd

echo "[2/8] Creating user 'herizon' and configuring autologin on console..."
if ! id "herizon" &>/dev/null; then
    useradd -m -s /bin/bash -G sudo herizon
fi
echo "herizon:herizon" | chpasswd
echo "root:herizon" | chpasswd
echo "herizon ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/herizon
chmod 0440 /etc/sudoers.d/herizon

mkdir -p /etc/systemd/system/getty@tty1.service.d
cat <<'EOF' > /etc/systemd/system/getty@tty1.service.d/autologin.conf
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin herizon --noclear %I $TERM
Type=idle
EOF

echo "[3/8] Installing Herizon AI control plane and CLI tools..."
mkdir -p /opt/herizon
cp -r "$SRC_REPO/li" /opt/herizon/
cp -r "$SRC_REPO/tests" /opt/herizon/
cp -r "$SRC_REPO/docs" /opt/herizon/

# Install into all python3 dist-packages locations
PY_VERSION=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
mkdir -p "/usr/local/lib/python$PY_VERSION/dist-packages"
mkdir -p "/usr/lib/python$PY_VERSION/dist-packages"
cp -r "$SRC_REPO/li" "/usr/local/lib/python$PY_VERSION/dist-packages/"
cp -r "$SRC_REPO/li" "/usr/lib/python$PY_VERSION/dist-packages/"

# Copy and install herizon CLI
cp "$SRC_REPO/li/herizon_cli.py" /usr/local/bin/herizon
chmod 0755 /usr/local/bin/herizon
ln -sf /usr/local/bin/herizon /usr/local/bin/intent-shell
ln -sf /usr/local/bin/herizon /usr/local/bin/herizon-shell

# Setup .bashrc for herizon user
cat <<'EOF' >> /home/herizon/.bashrc

# Herizon OS Login Greeting
if [ -t 0 ] && [ -z "${HERIZON_GREETED:-}" ]; then
    export HERIZON_GREETED=1
    /usr/local/bin/herizon status
fi
export PS1='\[\033[01;32m\]herizon@herizon-os\[\033[00m\]:\[\033[01;34m\]\w\[\033[00m\]\$ '
EOF
chown -R herizon:herizon /home/herizon /opt/herizon

# Test CLI inside build
echo "Testing installed CLI inside container:"
/usr/local/bin/herizon test

echo "[4/8] Building initramfs with live-boot hooks..."
mkdir -p /etc/initramfs-tools/conf.d
echo "RESUME=none" > /etc/initramfs-tools/conf.d/resume
echo "live-boot" >> /etc/initramfs-tools/modules || true
update-initramfs -u -k all

VMLINUZ=$(ls -1 /boot/vmlinuz-* | sort -V | tail -n 1)
INITRD=$(ls -1 /boot/initrd.img-* | sort -V | tail -n 1)

echo "Selected kernel: $VMLINUZ"
echo "Selected initrd: $INITRD"

cp "$VMLINUZ" "$ISO_ROOT/live/vmlinuz"
cp "$INITRD" "$ISO_ROOT/live/initrd.img"

echo "[5/8] Compressing root filesystem into squashfs..."
# Clean apt caches before compressing
apt-get clean
rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

cat <<'EOF' > /etc/exclude-squashfs.txt
proc
sys
dev
run
tmp
output
workspace
build
mnt
iso_root
media
lost+found
EOF

mksquashfs / "$ISO_ROOT/live/filesystem.squashfs" \
    -comp xz \
    -ef /etc/exclude-squashfs.txt \
    -p "proc d 0555 0 0" \
    -p "sys d 0555 0 0" \
    -p "dev d 0755 0 0" \
    -p "run d 0755 0 0" \
    -p "tmp d 1777 0 0" \
    -p "mnt d 0755 0 0" \
    -p "media d 0755 0 0"

echo "[6/8] Setting up ISOLINUX (BIOS) bootloader..."
cp /usr/lib/ISOLINUX/isolinux.bin "$ISO_ROOT/isolinux/"
cp /usr/lib/syslinux/modules/bios/ldlinux.c32 "$ISO_ROOT/isolinux/"
cp /usr/lib/syslinux/modules/bios/vesamenu.c32 "$ISO_ROOT/isolinux/"
cp /usr/lib/syslinux/modules/bios/libcom32.c32 "$ISO_ROOT/isolinux/"
cp /usr/lib/syslinux/modules/bios/libutil.c32 "$ISO_ROOT/isolinux/"
cp "$BUILD_DIR/isolinux.cfg" "$ISO_ROOT/isolinux/isolinux.cfg"

echo "[7/8] Setting up GRUB (UEFI) bootloader..."
cp "$BUILD_DIR/grub.cfg" "$ISO_ROOT/boot/grub/grub.cfg"

# Build standalone GRUB EFI executable
grub-mkstandalone \
    --format=x86_64-efi \
    --output="$ISO_ROOT/EFI/BOOT/BOOTX64.EFI" \
    --locales="" \
    --fonts="" \
    "boot/grub/grub.cfg=$BUILD_DIR/grub-early.cfg"

# Create efi.img FAT partition
dd if=/dev/zero of="$ISO_ROOT/boot/grub/efi.img" bs=1M count=8
mkfs.vfat -F 12 -n "HERIZON_EFI" "$ISO_ROOT/boot/grub/efi.img"
mmd -i "$ISO_ROOT/boot/grub/efi.img" ::/EFI ::/EFI/BOOT
mcopy -i "$ISO_ROOT/boot/grub/efi.img" "$ISO_ROOT/EFI/BOOT/BOOTX64.EFI" ::/EFI/BOOT/BOOTX64.EFI

echo "[8/8] Generating hybrid bootable ISO image with xorriso..."
ISO_OUTPUT="$OUTPUT_DIR/herizon-os-1.0-amd64.iso"
rm -f "$ISO_OUTPUT"

xorriso -as mkisofs \
    -iso-level 3 \
    -full-iso9660-filenames \
    -volid "HERIZON_OS_1_0" \
    -appid "Herizon OS 1.0 (Pure Herizon Live)" \
    -publisher "JE Horizon LLC" \
    -eltorito-boot isolinux/isolinux.bin \
    -eltorito-catalog isolinux/boot.cat \
    -no-emul-boot -boot-load-size 4 -boot-info-table \
    -isohybrid-mbr /usr/lib/ISOLINUX/isohdpfx.bin \
    -eltorito-alt-boot \
    -e boot/grub/efi.img \
    -no-emul-boot \
    -isohybrid-gpt-basdat \
    -output "$ISO_OUTPUT" \
    "$ISO_ROOT"

echo "Calculating SHA256..."
cd "$OUTPUT_DIR"
sha256sum "$(basename "$ISO_OUTPUT")" > "$(basename "$ISO_OUTPUT").sha256"
ISO_SHA256=$(cat "$(basename "$ISO_OUTPUT").sha256" | awk '{print $1}')
ISO_SIZE=$(stat -c%s "$ISO_OUTPUT")

cat <<EOF > "$OUTPUT_DIR/herizon-os-1.0-build-receipt.json"
{
  "image_name": "Herizon OS 1.0 Live Developer Beta",
  "artifact": "$(basename "$ISO_OUTPUT")",
  "format": "hybrid-iso9660-isolinux-grub-efi",
  "architecture": "amd64",
  "base_distribution": "Debian GNU/Linux 13 (trixie)",
  "kernel_version": "$(basename "$VMLINUZ")",
  "size_bytes": $ISO_SIZE,
  "sha256": "$ISO_SHA256",
  "built_at": "$(date -u +"%Y-%m-%dT%H:%M:%SZ")",
  "builder": "Herizon OS Docker Container Pipeline",
  "components": [
    "linux-image-amd64",
    "live-boot",
    "systemd",
    "python3",
    "herizon-ai-control-plane (li)",
    "intent-shell",
    "error-intelligence",
    "command-rag",
    "passports"
  ]
}
EOF

echo "================================================================================"
echo "  Herizon OS 1.0 ISO Build SUCCESSFUL!"
echo "  Output ISO: $ISO_OUTPUT"
echo "  Size:       $ISO_SIZE bytes ($(($ISO_SIZE / 1024 / 1024)) MB)"
echo "  SHA256:     $ISO_SHA256"
echo "================================================================================"
