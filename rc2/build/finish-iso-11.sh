#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" != inside ]]; then
  exec unshare -mn --propagation private bash "$0" inside
fi
B=/mnt/d/Herizon-RC2-20261220
R=$B/review17r11
S=$B/review15
F=Herizon-Linux-by-JE-Horizon-1.2.4.1-rc.2-amd64.iso
work=$R/build-scratch-11
image=/root/herizon-upgrade17r11/image
root=$image/root
lower=/root/herizon-upgrade17r9/image/upper:/root/herizon-upgrade17r8/image/upper:/root/herizon-upgrade17r7/image/upper:/root/herizon-upgrade17/image/upper:/root/herizon-upgrade16r5/image/upper:/root/herizon-upgrade16/image/upper:/root/herizon-upgrade15/image/upper:/root/rc2-1220/review11-upper:/root/herizon-upgrade10/native/upper:/root/herizon-upgrade10/rc1-root
test -f "$image/ready"
test -f "$R/$F.part" && test ! -e "$R/$F"
mount -t overlay overlay -o lowerdir="$lower",upperdir="$image/upper",workdir="$image/work" "$root"
trap 'umount "$work/after" "$work/before" "$root" 2>/dev/null || :' EXIT
mount -t iso9660 -o ro,loop "$S/$F" "$work/before"
mount -t iso9660 -o ro,loop "$R/$F.part" "$work/after"
xorriso -indev "$S/$F" -report_el_torito plain -report_system_area plain > "$work/before-boot.txt"
xorriso -indev "$R/$F.part" -report_el_torito plain -report_system_area plain > "$R/boot.txt"
python3 -B - "$work" "$R/boot.txt" <<'PY'
import hashlib
import re
import sys
from pathlib import Path

work, report_new = map(Path, sys.argv[1:])
earlier, current = work / "before", work / "after"
def files(root):
    return {file.relative_to(root) for file in root.rglob("*") if file.is_file()}
def report(path):
    text = path.read_text()
    lines = re.findall(r"^El Torito boot img : (.+)$", text, flags=re.M)
    rows = [line.split() for line in lines]
    assert [row[1] for row in rows] == ["BIOS", "UEFI"]
    assert all(row[2] == "y" for row in rows)
    assert "System area summary: MBR isohybrid cyl-align-off GPT" in text
    return rows
first = report(work / "before-boot.txt")
last = report(report_new)
assert first[0] == last[0] and first[1][:-1] == last[1][:-1]
assert files(current) == files(earlier)
count = 0
for name in sorted(files(earlier)):
    if name.as_posix() == "live/filesystem.squashfs":
        continue
    if name.as_posix() == "isolinux/boot.cat":
        a, b = (earlier / name).read_bytes(), (current / name).read_bytes()
        assert len(a) == len(b) == 2048
        assert a[:104] == b[:104] and a[108:] == b[108:]
        assert int.from_bytes(a[104:108], "little") == int(first[1][-1])
        assert int.from_bytes(b[104:108], "little") == int(last[1][-1])
        print("El Torito EFI catalog pointer follows its relocated image", first[1][-1], "to", last[1][-1])
        continue
    with (earlier / name).open("rb") as a, (current / name).open("rb") as b:
        assert hashlib.file_digest(a, "sha256").digest() == hashlib.file_digest(b, "sha256").digest(), name
    count += 1
print(f"{count} other ancillary ISO files match Review 15 byte-for-byte")
PY
live=$work/after/live/filesystem.squashfs
{
  awk '{print $2}' "$work/root-inputs.sha256"
  printf '%s\n' var/lib/dpkg/status var/lib/dpkg/info/{herizon-runtime,herizon-system}.md5sums
} | while IFS= read -r path; do
  unsquashfs -cat -processors 2 "$live" "$path" | cmp - "$root/$path"
done
grep -E 'El Torito boot img.*BIOS' "$R/boot.txt"
grep -E 'El Torito boot img.*UEFI' "$R/boot.txt"
umount "$work/after" "$work/before"
mv --no-clobber "$R/$F.part" "$R/$F"
test ! -e "$R/$F.part"
(cd "$R" && sha256sum "$F" > SHA256SUMS)
echo 'Verified Review 17 revision 11 ISO readback'

