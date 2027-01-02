# Rebuilding the four Herizon packages

Work in a new, disposable x86-64 Linux VM as root on a native Linux filesystem. Keep the VM free of secrets and shared folders. Package and image construction execute binary tools and Debian package scripts. Allow network access for fetching inputs and the optional Debian update. Build the Herizon packages offline after preparing the snapshot.

The package builder used Ubuntu 24.04 with Python 3.12, dpkg 1.22.6ubuntu6.7, gzip 1.12, binutils 2.42 and zstd 1.5.5. Install python3, python3-apt, python3-lz4, python3-zstandard, dpkg-dev, binutils, apt, gpgv, gnupg, gzip, xz-utils, zstd, lz4, tar, curl, util-linux, coreutils, squashfs-tools and xorriso. The image build used squashfs-tools 4.6.1 and xorriso 1.5.6. Tool versions, file modes and time zone matter.

## Inputs

Verify SHA256SUMS.asc with the published release key before unpacking the source. Its fingerprint is E7C4E1E6E2F7CB1618C5D067215F2D49752814B2. Verify the archive hashes against SHA256SUMS and check the key fingerprint through a trusted channel.

Start with the extracted Herizon-RC4-source directory in an otherwise empty working directory. The RC3-16 ISO and four RC3-16 Debian packages are binary inputs. They supply the existing desktop, runtime, model and cached packages. Their exact SHA-256 digests are recorded in tools/rc4/rc3.json.

~~~sh
set -eu
export LC_ALL=C TZ=UTC
src=$PWD/Herizon-RC4-source
(cd "$src" && sha256sum --quiet -c SHA256SUMS)
iso=Herizon-Linux-by-JE-Horizon-1.2.4.1-rc.3-amd64.iso
site=https://jehorizon.com/herizon-linux
mkdir input
curl -fLSs "$site/download/$iso" -o "$iso"
python3 -B - "$src/tools/rc4/rc3.json" "$iso" "$site" <<'PY'
from pathlib import Path
import hashlib, json, subprocess, sys
spec=json.loads(Path(sys.argv[1]).read_bytes())
def check(path,digest):
    with path.open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest()!=digest:
            raise ValueError(path)
check(Path(sys.argv[2]),spec['iso'])
for name,digest in sorted(spec['packages'].items()):
    target=Path('input')/name
    subprocess.run(['curl','-fLSs',sys.argv[3]+'/apt/pool/main/h/herizon/'+name,'-o',target],check=True)
    check(target,digest)
PY
xorriso -abort_on FAILURE -osirrox on -indev "$iso" -extract /live/filesystem.squashfs stock.squashfs -end
unsquashfs -d base stock.squashfs
~~~

Keep the stock directory unmodified. The original live media also carries three small compatibility overlays. Remastering preserves those overlays and verifies each hash.

## Offline inputs and packages

The proof directory contains the exact Debian lists and the signed Herizon development repository metadata. The lock records the SHA-256 and size of each cached package. The builder regenerates the three development extensions and checks the signed index. It needs no private signing key.

~~~sh
python3 -B "$src/tools/rc4/prepare_snapshot.py" "$PWD" "$src/proof"
~~~

If historical Debian files have rotated off their mirrors, the alternative is to extract the verified RC4 herizon-system package into a new directory with dpkg-deb -x. Check the file against the packages map in build.json before extracting it. Run the following in place of the preceding preparation command in a clean workspace. The supplied directory must contain the extracted var/cache/herizon/app-packs directory. Only the locked input archives are reused.

~~~sh
python3 -B "$src/tools/rc4/prepare_snapshot.py" "$PWD" "$src/proof" --recovered "$PWD/recovered"
~~~

Disconnect networking for package construction. Compare all four output digests with the signed source archive.

~~~sh
python3 -B "$src/tools/rc4/build.py" input base build
python3 -B - "$src/build.json" <<'PY'
import hashlib,json,sys
from pathlib import Path
pins=json.loads(Path(sys.argv[1]).read_bytes())['packages']
if len(pins)!=4 or set(pins)!={p.name for p in Path('build').glob('*.deb')}:
    raise ValueError('package set')
for name,want in sorted(pins.items()):
    with (Path('build')/name).open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest()!=want:
            raise ValueError(name)
    print('verified',name)
PY
~~~

## Image construction

The additional steps below describe how to remaster the live image. Independent verification of package bytes and comparison of the complete ISO are separate checks. Debian mirrors change, and the kernel, generated initramfs, logs and filesystem timestamps can change the image digest. The installed.tsv file records the package versions in the published image. Exact image reproduction is not promised.

The Debian update script copies the verified base, isolates mounts and processes, binds a temporary resolver, and updates the Debian trixie and trixie-security sources with signature verification enabled. It installs nftables. It needs network access and stops if Debian 13.8 or the target kernel is missing. If the repositories have moved on, compare their versions with installed.tsv and use a suitable authenticated historical snapshot before attempting a historical rebuild. Do not disable signature checks or use an unauthenticated mirror.

~~~sh
bash "$src/tools/update-debian.sh"
# Return to offline operation.
bash "$src/tools/rc4/install.sh" upstream build image
bash "$src/tools/rc4/iso.sh" "$iso" image media
cat media/media.sha256
~~~

The ISO tool reads back the live filesystem, kernel and initramfs. Before distributing a derived build, check the boot menus and installer in an isolated VM, inventory any modified components, and use a distinct release identifier and signing key.
