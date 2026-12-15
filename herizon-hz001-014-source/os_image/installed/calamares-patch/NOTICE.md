# Calamares partition module

The Herizon partition module is based on Calamares 3.3.14, Debian source version
3.3.14-1. The upstream project is https://github.com/calamares/calamares.
The modified `PartitionLabelsView.cpp` credits Aurélien Gâteau (2014) and
Teo Mrnjavac (2015–2016) and is licensed under GPL-3.0-or-later.

Herizon changes three text-pen assignments to use the active window-text
palette. This modified component retains its GPL terms. Herizon's MIT license
covers its separate original source and does not replace the Calamares license.
The stock Debian partition module is retained; this module loads first from
`/usr/lib/herizon/calamares/modules/partition`.

This directory contains the exact patch, build recipe, source checksums,
Debian copyright notice and GPL text. The corresponding source archives and
release source are provided with the release at
https://github.com/jarvist0254/herizon-linux/releases/tag/v1.2.0-rc1.

To build in an isolated Debian trixie container with Calamares 3.3.14-1,
mount these files at `/qualification`. Place the three checksum-listed files
from https://deb.debian.org/debian/pool/main/c/calamares/ in
`/qualification/debian-source-inputs/`, then run `bash /qualification/build-recipe.sh`.
The recipe installs build dependencies inside that container. Its generated
module and descriptor appear beneath `/qualification/staged/`.
The integration depends on the exact Calamares version used for compilation.
When Debian updates Calamares, Herizon must rebuild and qualify the module,
then publish the matching signed integration package to permit that upgrade.
This prevents loading an untested module against a changed installer library.
