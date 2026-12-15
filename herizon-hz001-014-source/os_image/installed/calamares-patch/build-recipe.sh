#!/bin/bash
set -euo pipefail

# Inputs are the SHA-256-addressed objects copied into debian-source-inputs/.
cd /qualification/debian-source-inputs
sha256sum -c source-input-sha256.txt

# Verify the exact signed source descriptor before unpacking.
apt-get update
apt-get install -y --no-install-recommends debian-keyring
gpgv --keyring /usr/share/keyrings/debian-keyring.gpg /qualification/debian-source-inputs/calamares_3.3.14-1.dsc

dpkg-source -x calamares_3.3.14-1.dsc /tmp/calamares-debian-source
cd /tmp/calamares-debian-source
set +e
python3 /qualification/test_partition_label_contrast.py /tmp/calamares-debian-source/src/modules/partition/gui/PartitionLabelsView.cpp
red_status=$?
set -e
test "$red_status" -ne 0
patch -p1 < /qualification/partition-label-contrast.patch
python3 /qualification/test_partition_label_contrast.py /tmp/calamares-debian-source/src/modules/partition/gui/PartitionLabelsView.cpp

# The r21 image has Calamares 3.3.14-1 installed. Resolve build dependencies
# only from the signed Debian trixie/trixie-security source indexes.
cat > /etc/apt/sources.list.d/calamares-build-deps.sources <<EOF
Types: deb-src
URIs: https://deb.debian.org/debian
Suites: trixie
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg

Types: deb-src
URIs: https://security.debian.org/debian-security
Suites: trixie-security
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg
EOF
apt-get update
apt-get build-dep --yes --no-install-recommends calamares=3.3.14-1

cmake -S . -B /tmp/calamares-build \
  -DCMAKE_INSTALL_PREFIX=/usr \
  -DCMAKE_INSTALL_LIBDIR=lib/herizon \
  -DCMAKE_BUILD_TYPE=Release \
  -DBUILD_TESTING=OFF \
  -DDEBUG_PARTITION_UNSAFE=OFF \
  -DDEBUG_PARTITION_BAIL_OUT=ON \
  -DDEBUG_PARTITION_SKIP=OFF
cmake --build /tmp/calamares-build --target calamares_viewmodule_partition --parallel 2

# Run the generated install script so CMake strips the build-tree RUNPATH.
DESTDIR=/qualification/cmake-install-root \
  cmake -P /tmp/calamares-build/src/modules/partition/cmake_install.cmake
install -D -m 0644 \
  /qualification/cmake-install-root/usr/lib/herizon/calamares/modules/partition/libcalamares_viewmodule_partition.so \
  /qualification/staged/usr/lib/herizon/calamares/modules/partition/libcalamares_viewmodule_partition.so
install -D -m 0644 \
  /qualification/cmake-install-root/usr/lib/herizon/calamares/modules/partition/module.desc \
  /qualification/staged/usr/lib/herizon/calamares/modules/partition/module.desc
install -D -m 0644 debian/copyright \
  /qualification/staged/usr/share/doc/herizon-calamares-contrast/debian-copyright
install -D -m 0644 /usr/share/common-licenses/GPL-3 \
  /qualification/staged/usr/share/doc/herizon-calamares-contrast/GPL-3

readelf -d /qualification/staged/usr/lib/herizon/calamares/modules/partition/libcalamares_viewmodule_partition.so
ldd -r /qualification/staged/usr/lib/herizon/calamares/modules/partition/libcalamares_viewmodule_partition.so

