set -euo pipefail
sudo -n python3 - <<'PY'
import hashlib,json,pathlib,pwd,subprocess
sha=lambda p: hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()
fs=subprocess.check_output(['findmnt','-n','-o','FSTYPE','/'],text=True).strip()
source=subprocess.check_output(['findmnt','-n','-o','SOURCE','/'],text=True).strip()
serial=subprocess.check_output(['lsblk','-dn','-o','SERIAL','/dev/sda'],text=True).strip()
virt=subprocess.check_output(['systemd-detect-virt'],text=True).strip()
row={'guest_dmi_uuid':pathlib.Path('/sys/class/dmi/id/product_uuid').read_text().strip().lower(),
 'vdi_serial':serial,'root_filesystem':fs,'root_source':source,'virtualization':virt,
 'firmware':'efi' if pathlib.Path('/sys/firmware/efi').exists() else 'bios',
 'installed_marker':pathlib.Path('/etc/herizon/installed').is_file(),
 'account_uid':pwd.getpwnam('hztester').pw_uid,
 'source_manifest_sha256':sha('/opt/herizon/source-inputs.json'),
 'boot_acceptance_sha256':sha('/opt/herizon/boot_acceptance.py'),
 'boot_id':pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
print(json.dumps(row,sort_keys=True))
PY
