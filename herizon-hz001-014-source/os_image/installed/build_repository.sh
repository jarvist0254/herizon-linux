#!/bin/bash
set -euo pipefail
[[ $# -eq 3 ]] || { echo 'Usage: build_repository.sh PACKAGE_DIR NEW_OUTPUT_DIR SIGNING_KEY_ID' >&2; exit 2; }
packages=$(realpath "$1")
output=$2
key=$3
[[ "$key" =~ ^[A-Fa-f0-9]{40,64}$ ]] || { echo 'A full signing-key fingerprint is required' >&2; exit 2; }
[[ ! -e "$output" ]] || { echo 'Refusing existing repository output' >&2; exit 2; }
gpg --batch --list-secret-keys "$key" >/dev/null 2>&1 || { echo 'Signing key is unavailable' >&2; exit 2; }
command -v apt-ftparchive >/dev/null
mkdir -p "$output/pool/main" "$output/dists/trixie/main/binary-amd64"
find "$packages" -maxdepth 1 -type f -name 'herizon-*.deb' -exec cp -- {} "$output/pool/main/" \;
compgen -G "$output/pool/main/herizon-*.deb" >/dev/null || { echo 'No Herizon packages' >&2; exit 2; }
cd "$output"
apt-ftparchive packages pool/main > dists/trixie/main/binary-amd64/Packages
gzip -n -c dists/trixie/main/binary-amd64/Packages > dists/trixie/main/binary-amd64/Packages.gz
expires=$(date -Ru -d '+30 days')
# apt-ftparchive does not emit Valid-Until from a Release::Valid-Until option.
# Write the field explicitly before signing; expired indexes must fail APT.
printf 'Valid-Until: %s\n' "$expires" > dists/trixie/Release
apt-ftparchive -o APT::FTPArchive::Release::Origin='JE Herizon' \
 -o APT::FTPArchive::Release::Label='Herizon Linux' \
 -o APT::FTPArchive::Release::Suite=trixie \
 -o APT::FTPArchive::Release::Codename=trixie \
 -o APT::FTPArchive::Release::Architectures=amd64 \
 -o APT::FTPArchive::Release::Components=main \
 release dists/trixie >> dists/trixie/Release
gpg --batch --local-user "$key" --digest-algo SHA256 --clearsign --output dists/trixie/InRelease dists/trixie/Release
gpg --batch --local-user "$key" --digest-algo SHA256 --detach-sign --output dists/trixie/Release.gpg dists/trixie/Release
gpg --batch --export "$key" > herizon-archive-keyring.gpg
gpgv --keyring "$PWD/herizon-archive-keyring.gpg" dists/trixie/InRelease
echo 'Signed repository staged. Host and verify it before enabling the installed APT source.'
