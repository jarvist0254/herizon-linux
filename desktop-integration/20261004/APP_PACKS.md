# Debian app catalog and offline packs

**Status:** source catalog and cache/installer tooling prepared. The ISO builder and desktop UI still need to consume these artifacts; no host package state, VM, or service was changed.

The catalog contains exactly **200 unique direct package selections**: 30 core packages plus 170 packages in nine user-selectable packs. It describes curated Debian 13 trixie packages, not a universal top-200 application ranking. Dependency packages downloaded to complete installs are additional and do not count toward the 200 selections.

Popularity context was snapshotted from Debian Popcon `by_vote.gz` at `2026-10-04T10:13:53Z`; the JSON records rank, installed, and regular-use vote counters for all 200 selected package names. Example snapshot ranks are Git 297, Firefox ESR 821, Chromium 2367, VLC 12258, and Nheko 14512. Popcon describes its data as voluntarily reported package installation and use data, anonymized and updated daily, so these numbers provide a biased sample rather than global app usage. No Popcon client was installed or enabled.

All 200 selected direct names were found in Debian's amd64 trixie `main` package index (`Packages.xz`, served with last-modified `2026-09-12`); the Debian packages site is linked below as the browsable package catalog. This verifies direct package-name presence in that snapshot; it does not establish dependency closure, successful install, or present-day availability beyond the snapshot. The build script uses only the fixed Debian trixie and trixie-security `main` repositories.

`os_image/prepare_app_packs.sh` is guarded for an isolated root image build. It downloads each optional pack and APT's dependency closure into a pack-specific archive cache using `--download-only`; it installs no packages. The runtime module only accepts one explicit optional pack ID, checks its local archive cache, and calls APT with `--no-download` and `--no-install-recommends`, passing only cataloged direct package names. It accepts no arbitrary package names or APT arguments. Cache preparation does not enable or start services; automatic install-time service behavior remains subject to package maintainer scripts and must be covered by the final image integration policy.

Primary sources:

- [Debian Popularity Contest](https://popcon.debian.org/) explains the opt-in data collection, daily anonymization/publication, and the rankable `by_vote.gz` download.
- [Debian package search for trixie](https://packages.debian.org/trixie/) is the official binary-package catalog.
- [Debian trixie release information](https://www.debian.org/releases/trixie/) identifies the stable release family used for this selection.

Validation run: `python -m pytest tests/test_app_packs.py -q` passed (8 tests); `bash -n os_image/prepare_app_packs.sh` passed. No Docker build, ISO build, or guest install was run.
