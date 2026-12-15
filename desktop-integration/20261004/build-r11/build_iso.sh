#!/usr/bin/env bash
set -euo pipefail
[[ "${HERIZON_IMAGE_BUILD:-}" == 1 ]] || { echo 'Run only inside the isolated image builder'; exit 2; }
VERSION="${HERIZON_VERSION:-1.2.0-rc1}"
PACKAGE_VERSION="${HERIZON_PACKAGE_VERSION:-1.2.0~rc1}"
[[ "$VERSION" =~ ^[a-zA-Z0-9.-]+$ ]] || { echo 'Invalid version'; exit 2; }
ISO_OUTPUT="/output/herizon-os-${VERSION}-amd64.iso"
[[ ! -e "$ISO_OUTPUT" ]] || { echo "Refusing to overwrite $ISO_OUTPUT"; exit 2; }
test -f /source/source-inputs.json
mkdir -p /output /iso_root/live /iso_root/isolinux /iso_root/boot/grub /iso_root/EFI/BOOT /opt/herizon

# Use only a captured Python source set and the curated offline guide.
rm -rf /opt/herizon/li /opt/herizon/knowledge /opt/herizon/app-packs
cp -r /source/li /opt/herizon/
cp -r /source/knowledge /opt/herizon/
test -f /models/registry.json
mkdir -p /opt/herizon/models
cp -a /models/. /opt/herizon/models/
test -f /controller/controller.json
mkdir -p /opt/herizon/controller
cp -a /controller/. /opt/herizon/controller/
cp -r /source/app-packs /opt/herizon/
cp /source/source-inputs.json /opt/herizon/
cp /build/boot_acceptance.py /opt/herizon/
cp /source/os_image/installed/herizon-backports.sources /etc/apt/sources.list.d/
cp /source/os_image/installed/backports.conf /etc/apt/preferences.d/herizon-backports
# Refresh the optional offline cache in this isolated image environment.
HERIZON_APP_PACKS_IMAGE_BUILD=1 bash /source/os_image/prepare_app_packs.sh /opt/herizon/app-packs/catalog.json /var/cache/herizon/app-packs
test -d /tooling
mkdir -p /build/packages
cp /tooling/herizon-*.deb /build/packages/
test -f /build/herizon-archive-keyring.asc
# GPG creates a keybox even when only displaying a public key. Keep that
# inspection state in the excluded temporary tree, outside the shipped root.
GNUPGHOME="$(mktemp -d /tmp/herizon-public-key-check.XXXXXX)" gpg --no-options --batch --show-keys /build/herizon-archive-keyring.asc > /output/archive-public-key.txt
test -f /calamares-overlay/overlay-inputs.json
test "$(dpkg-query -W -f='${Version}' calamares)" = "$(python3 -c 'import json; print(json.load(open("/calamares-overlay/overlay-inputs.json"))["calamares_version"])')"
PYTHONPATH=/source python3 /source/os_image/installed/package_system.py --source /source --output /build/packages --version "$PACKAGE_VERSION" --public-key /build/herizon-archive-keyring.asc --calamares-overlay /calamares-overlay
# The packaged Debian settings are used as a recorded reference, then replaced
# with the separately owned Herizon configuration. Do not overwrite dpkg files.
if dpkg-query -W -f='${Status}' calamares-settings-debian 2>/dev/null | grep -q 'install ok installed'; then
  tar -czf /output/debian-calamares-reference.tar.gz /etc/calamares /usr/share/calamares/helpers
  DEBIAN_FRONTEND=noninteractive apt-get purge -y calamares-settings-debian
fi
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends /build/packages/*.deb
cp /build/herizon-wallpaper-official.png /etc/calamares/branding/herizon/
cp /source/os_image/installed/desktop_tune.sh /usr/local/bin/herizon-desktop-tune
chmod 0755 /usr/local/bin/herizon-desktop-tune
cp /source/os_image/installed/desktop_launcher_trust.py /usr/local/bin/herizon-trust-desktop-launchers
chmod 0755 /usr/local/bin/herizon-trust-desktop-launchers
cat > /usr/local/bin/herizon <<'EOF'
#!/bin/sh
export PYTHONPATH=/opt/herizon:/opt/herizon/python
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false
exec /usr/bin/python3 -m li.herizon_cli "$@"
EOF
chmod 0755 /usr/local/bin/herizon
for entry in desktop_bubble app_pack_ui; do
  cat > "/usr/local/bin/herizon-${entry}" <<EOF
#!/bin/sh
export PYTHONPATH=/opt/herizon:/opt/herizon/python
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false
export LD_LIBRARY_PATH=/opt/herizon/llama
exec /usr/bin/python3 -m li.${entry}
EOF
  chmod 0755 "/usr/local/bin/herizon-${entry}"
done
cat > /opt/herizon/install_pack.py <<'EOF'
import sys
sys.path.insert(0, '/opt/herizon')
from li.app_pack_task import main
raise SystemExit(main())
EOF
cat > /usr/local/bin/herizon-app-pack <<'EOF'
#!/bin/sh
exec /usr/bin/python3 -I /opt/herizon/install_pack.py "$@"
EOF
chmod 0755 /usr/local/bin/herizon-app-pack
mkdir -p /var/log/herizon/app-packs
chmod 0755 /var/log/herizon /var/log/herizon/app-packs
ln -sf /usr/local/bin/herizon /usr/local/bin/intent-shell
ln -sf /usr/local/bin/herizon /usr/local/bin/herizon-shell
cat > /etc/os-release <<EOF
NAME="Herizon OS"
PRETTY_NAME="Herizon OS ${VERSION} (Offline Developer)"
ID=herizon
ID_LIKE=debian
VERSION="${VERSION}"
VERSION_ID="${VERSION}"
VERSION_CODENAME="trixie"
EOF
echo herizon-os > /etc/hostname
: > /etc/machine-id
rm -f /var/lib/dbus/machine-id
printf '127.0.0.1 localhost\n127.0.1.1 herizon-os\n::1 localhost\n' > /etc/hosts
printf 'Herizon OS %s — Debian 13 based offline developer live environment\nUse: herizon status | herizon ask <question> | herizon intent [--execute] inspect system | herizon test\nDeveloper account: herizon / herizon (passwordless sudo).\n' "$VERSION" > /etc/issue
cp /etc/issue /etc/motd
if ! id herizon >/dev/null 2>&1; then useradd -m -s /bin/bash -G sudo herizon; fi
echo herizon:herizon | chpasswd
passwd -l root
echo 'herizon ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/herizon
chmod 0440 /etc/sudoers.d/herizon
mkdir -p /etc/systemd/system/getty@tty1.service.d
cat > /etc/systemd/system/getty@tty1.service.d/autologin.conf <<'EOF'
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin herizon --noclear %I $TERM
Type=idle
EOF
cat >> /home/herizon/.bashrc <<'EOF'
if [ -t 0 ] && [ -z "${HERIZON_GREETED:-}" ]; then
  export HERIZON_GREETED=1
  printf 'Welcome to Herizon.\nUse herizon --help for commands, or open Herizon Chat from the menu.\n'
fi
EOF
mkdir -p /home/herizon/Documents /home/herizon/Desktop /home/herizon/.config/autostart /home/herizon/.config/xfce4/xfconf/xfce-perchannel-xml /etc/lightdm/lightdm.conf.d /usr/share/applications
cat > /etc/lightdm/lightdm.conf.d/50-herizon.conf <<'EOF'
[Seat:*]
autologin-user=herizon
autologin-user-timeout=0
user-session=xfce
greeter-session=lightdm-gtk-greeter
EOF
cat > /usr/share/applications/herizon-chat.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Herizon Chat
Comment=Local assistance for your desktop and selected documents
Exec=/usr/local/bin/herizon-desktop_bubble
Icon=herizon-chat
Categories=Utility;
Terminal=false
EOF
cp /usr/share/applications/herizon-chat.desktop /home/herizon/.config/autostart/
cat > /usr/share/applications/herizon-app-packs.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Herizon App Packs
Comment=Install optional apps from the offline collection
Exec=/usr/local/bin/herizon-app_pack_ui
Icon=herizon-app-packs
Categories=System;
Terminal=false
EOF
cp /usr/share/applications/herizon-app-packs.desktop /home/herizon/Desktop/
mkdir -p /usr/share/icons/hicolor/scalable/apps
cp /build/herizon-logo.svg /usr/share/icons/hicolor/scalable/apps/herizon-logo.svg
cp /build/herizon-logo.svg /usr/share/icons/hicolor/scalable/apps/herizon-chat.svg
cp /build/herizon-logo.svg /usr/share/icons/hicolor/scalable/apps/herizon-app-packs.svg
chmod 0644 /usr/share/icons/hicolor/scalable/apps/herizon-logo.svg /usr/share/icons/hicolor/scalable/apps/herizon-chat.svg /usr/share/icons/hicolor/scalable/apps/herizon-app-packs.svg
gtk-update-icon-cache -f /usr/share/icons/hicolor >/dev/null 2>&1 || true
chmod 0755 /home/herizon/Desktop/herizon-app-packs.desktop
cat > /home/herizon/.config/xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfwm4" version="1.0"><property name="general" type="empty"><property name="theme" type="string" value="Greybird-dark"/><property name="use_compositing" type="bool" value="true"/><property name="show_shadow" type="bool" value="true"/></property></channel>
EOF
cat > /home/herizon/.config/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xsettings" version="1.0"><property name="Net" type="empty"><property name="ThemeName" type="string" value="Greybird-dark"/><property name="IconThemeName" type="string" value="Papirus-Dark"/></property></channel>
EOF
mkdir -p /usr/share/backgrounds/herizon
cp /build/herizon-wallpaper-official.png /usr/share/backgrounds/herizon/
chmod 0644 /usr/share/backgrounds/herizon/herizon-wallpaper-official.png
mkdir -p /etc/xdg/xfce4/xfconf/xfce-perchannel-xml
cat > /etc/xdg/xfce4/xfconf/xfce-perchannel-xml/xfce4-desktop.xml <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfce4-desktop" version="1.0"><property name="backdrop" type="empty"><property name="screen0" type="empty"><property name="monitor0" type="empty"><property name="workspace0" type="empty"><property name="last-image" type="string" value="/usr/share/backgrounds/herizon/herizon-wallpaper-official.png"/></property></property></property></property></channel>
EOF
mkdir -p /etc/lightdm
cat > /etc/lightdm/lightdm-gtk-greeter.conf <<'EOF'
[greeter]
background=/usr/share/backgrounds/herizon/herizon-wallpaper-official.png
theme-name=Greybird-dark
icon-theme-name=Papirus-Dark
font-name=DejaVu Sans 11
xft-antialias=true
EOF
mkdir -p /home/herizon/.config/xfce4/xfconf/xfce-perchannel-xml
cat > /home/herizon/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-desktop.xml <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfce4-desktop" version="1.0"><property name="backdrop" type="empty"><property name="screen0" type="empty"><property name="monitor0" type="empty"><property name="workspace0" type="empty"><property name="image-style" type="int" value="4"/><property name="last-image" type="string" value="/usr/share/backgrounds/herizon/herizon-wallpaper-official.png"/></property></property></property></property></channel>
EOF
cat > /usr/local/bin/herizon-wallpaper <<'EOF'
#!/bin/sh
# Apply the Herizon backdrop to every connected output at login.
# xfdesktop builds the property path from the RandR output name
# (e.g. monitorVGA-1) and never reads the numeric monitor0 form, so
# discover outputs with xrandr and set every known property form live.
img=/usr/share/backgrounds/herizon/herizon-wallpaper-official.png
outs=""
for i in $(seq 1 30); do
  outs=$(xrandr --query 2>/dev/null | sed -n 's/^\([^ ]*\) connected.*/\1/p')
  if [ -n "$outs" ]; then break; fi
  sleep 2
done
if [ -z "$outs" ]; then outs="VGA-1"; fi
for o in $outs; do
  for ws in workspace0 workspace1 workspace2 workspace3; do
    xfconf-query -c xfce4-desktop -p "/backdrop/screen0/monitor$o/$ws/last-image" --create -t string -s "$img" >/dev/null 2>&1 || true
    xfconf-query -c xfce4-desktop -p "/backdrop/screen0/monitor$o/$ws/image-style" --create -t int -s 4 >/dev/null 2>&1 || true
  done
  xfconf-query -c xfce4-desktop -p "/backdrop/screen0/monitor$o/last-image" --create -t string -s "$img" >/dev/null 2>&1 || true
  xfconf-query -c xfce4-desktop -p "/backdrop/screen0/monitor$o/last-single-image" --create -t string -s "$img" >/dev/null 2>&1 || true
  xfconf-query -c xfce4-desktop -p "/backdrop/screen0/monitor$o/image-style" --create -t int -s 4 >/dev/null 2>&1 || true
done
EOF
chmod 0755 /usr/local/bin/herizon-wallpaper
mkdir -p /home/herizon/.config/autostart
cat > /home/herizon/.config/autostart/herizon-wallpaper.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Herizon Wallpaper
Exec=/usr/local/bin/herizon-wallpaper
NoDisplay=true
X-GNOME-Autostart-enabled=true
EOF
cat > /home/herizon/.config/autostart/herizon-desktop-tune.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Herizon Desktop Tune
Exec=/usr/local/bin/herizon-desktop-tune
NoDisplay=true
X-GNOME-Autostart-enabled=true
EOF
cat > /home/herizon/Documents/Welcome.txt <<'EOF'
Welcome to Herizon.
Open Chat for local assistance. AI starts off and ordinary apps work independently.
Use Herizon App Packs to install optional apps without downloading them.
This developer live session resets after shutdown. Keep separate backups.
Choose Install Herizon to keep files, settings and Herizon state on disk.
uv and Ruff are included for development; Nuclei and Trivy are included for security work.
EOF
cat > /usr/local/bin/herizon-install <<'EOF'
#!/bin/sh
[ ! -f /etc/herizon/installed ] || exit 0
if sudo -n /usr/bin/true 2>/dev/null; then
  exec sudo -n -- /usr/bin/env GTK_THEME=Greybird-dark QT_QPA_PLATFORMTHEME=gtk3 /usr/bin/calamares
fi
exec pkexec /usr/bin/calamares
EOF
chmod 0755 /usr/local/bin/herizon-install
cat > /usr/share/applications/herizon-install.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=Install Herizon
Comment=Install Herizon to a selected disk and keep your files after restart
Exec=/usr/local/bin/herizon-install
Icon=herizon-logo
Categories=System;
Terminal=false
EOF
cp /usr/share/applications/herizon-install.desktop /home/herizon/Desktop/
chmod 0755 /home/herizon/Desktop/herizon-install.desktop
ln -sf /lib/systemd/system/lightdm.service /etc/systemd/system/display-manager.service
ln -sf /lib/systemd/system/graphical.target /etc/systemd/system/default.target
cat > /etc/systemd/system/herizon-acceptance.service <<'EOF'
[Unit]
Description=Herizon offline developer acceptance evidence
After=local-fs.target
ConditionKernelCommandLine=herizon.verify=1
[Service]
Type=oneshot
User=herizon
Environment=PYTHONPATH=/opt/herizon:/opt/herizon/python
WorkingDirectory=/opt/herizon
ExecStart=/usr/bin/python3 /opt/herizon/boot_acceptance.py
StandardOutput=tty
StandardError=tty
TTYPath=/dev/ttyS1
[Install]
WantedBy=multi-user.target
EOF
mkdir -p /etc/systemd/system/multi-user.target.wants
ln -sfn ../herizon-acceptance.service /etc/systemd/system/multi-user.target.wants/herizon-acceptance.service
chown -R herizon:herizon /home/herizon

# Qualify the installed entry point, with the same account used in the live image.
runuser -u herizon -- /usr/local/bin/herizon --json test | tee /output/container-selftest.json
runuser -u herizon -- python3 /opt/herizon/boot_acceptance.py --container | tee /output/container-ai-acceptance.log
cp /opt/herizon/models/registry.json /output/model-registry.json
cp /opt/herizon/controller/controller.json /output/controller-registry.json
cp /opt/herizon/app-packs/catalog.json /output/app-catalog.json
cp /opt/herizon/python-packages.json /opt/herizon/python-wheels.sha256 /output/
dpkg-query -W -f='${Package}\t${Version}\t${Architecture}\n' > /output/packages.tsv
cp /source/os_image/installed/tooling-lock.json /output/upstream-releases.json
cp /var/cache/herizon/app-packs/app-pack-versions.tsv /output/
cp /build/packages/*.deb /output/
cp /opt/herizon/source-inputs.json /output/source-inputs.json
mkdir -p /etc/initramfs-tools/conf.d
echo RESUME=none > /etc/initramfs-tools/conf.d/resume
update-initramfs -u -k all
VMLINUZ=$(find /boot -maxdepth 1 -name 'vmlinuz-*' | sort -V | tail -n 1)
INITRD=$(find /boot -maxdepth 1 -name 'initrd.img-*' | sort -V | tail -n 1)
cp "$VMLINUZ" /iso_root/live/vmlinuz
cp "$INITRD" /iso_root/live/initrd.img
cat > /build/excludes <<'EOF'
proc
sys
dev
run
tmp
output
source
models
controller
tooling
build
workspace
iso_root
mnt
media
wheels
lost+found
.dockerenv
root/.gnupg
EOF
apt-get clean
mksquashfs / /iso_root/live/filesystem.squashfs -processors 4 -mem 1G -comp xz -ef /build/excludes \
  -p 'proc d 0555 0 0' -p 'sys d 0555 0 0' -p 'dev d 0755 0 0' \
  -p 'run d 0755 0 0' -p 'tmp d 1777 0 0' -p 'mnt d 0755 0 0' -p 'media d 0755 0 0'
cp /usr/lib/ISOLINUX/isolinux.bin /iso_root/isolinux/
for file in ldlinux.c32 vesamenu.c32 libcom32.c32 libutil.c32; do cp "/usr/lib/syslinux/modules/bios/$file" /iso_root/isolinux/; done
cp /build/isolinux.cfg /iso_root/isolinux/
cp /build/grub.cfg /iso_root/boot/grub/
grub-mkstandalone --format=x86_64-efi --output=/iso_root/EFI/BOOT/BOOTX64.EFI --locales='' --fonts='' 'boot/grub/grub.cfg=/build/grub-early.cfg'
dd if=/dev/zero of=/iso_root/boot/grub/efi.img bs=1M count=8
mkfs.vfat -F 12 -n HERIZON_EFI /iso_root/boot/grub/efi.img
mmd -i /iso_root/boot/grub/efi.img ::/EFI ::/EFI/BOOT
mcopy -i /iso_root/boot/grub/efi.img /iso_root/EFI/BOOT/BOOTX64.EFI ::/EFI/BOOT/BOOTX64.EFI
xorriso -as mkisofs -iso-level 3 -full-iso9660-filenames -volid HERIZON_OFFLINE \
  -appid "Herizon ${VERSION} Offline Developer" -publisher 'JE Horizon LLC' \
  -eltorito-boot isolinux/isolinux.bin -eltorito-catalog isolinux/boot.cat \
  -no-emul-boot -boot-load-size 4 -boot-info-table -isohybrid-mbr /usr/lib/ISOLINUX/isohdpfx.bin \
  -eltorito-alt-boot -e boot/grub/efi.img -no-emul-boot -isohybrid-gpt-basdat \
  -output "$ISO_OUTPUT" /iso_root
sha256sum "$ISO_OUTPUT" > "$ISO_OUTPUT.sha256"
python3 - "$ISO_OUTPUT" "$VMLINUZ" "$VERSION" <<'PY'
import hashlib,json,pathlib,sys,datetime
iso=pathlib.Path(sys.argv[1])
receipt={'artifact':iso.name,'version':sys.argv[3],'release_track':'developer',
 'format':'hybrid-iso9660-isolinux-grub-efi','architecture':'amd64',
 'base_distribution':'Debian GNU/Linux 13 (trixie)','kernel':pathlib.Path(sys.argv[2]).name,
 'size_bytes':iso.stat().st_size,'sha256':None,
 'source_inputs_sha256':hashlib.sha256(pathlib.Path('/output/source-inputs.json').read_bytes()).hexdigest(),
 'packages_sha256':hashlib.sha256(pathlib.Path('/output/packages.tsv').read_bytes()).hexdigest(),
 'built_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),
 'container_selftest':json.loads(pathlib.Path('/output/container-selftest.json').read_text()),
 'boot_verification':'NOT_CHECKED: consult separate VM guest evidence',
 'trained_models_included':2,'trained_outputs_included':14,
 'trained_model_count_scope':'backbones; routing extension shares the semantic encoder',
 'trained_backbones_included':2,'trained_routing_extensions_included':1,
 'route_head_shares_encoder':True,
 'model_registry_sha256':hashlib.sha256(pathlib.Path('/output/model-registry.json').read_bytes()).hexdigest(),
 'python_packages_sha256':hashlib.sha256(pathlib.Path('/output/python-packages.json').read_bytes()).hexdigest(),
 'main_controller_included':json.loads(pathlib.Path('/output/controller-registry.json').read_text()),
 'app_catalog_sha256':hashlib.sha256(pathlib.Path('/output/app-catalog.json').read_bytes()).hexdigest(),
 'desktop':'Xfce/X11 with optional local AI chat bubble',
 'production_qualification':'NOT_CHECKED'}
hasher=hashlib.sha256()
with iso.open('rb') as stream:
 for chunk in iter(lambda:stream.read(1024*1024),b''): hasher.update(chunk)
receipt['sha256']=hasher.hexdigest()
pathlib.Path('/output/build-receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
print(json.dumps(receipt,indent=2))
PY
