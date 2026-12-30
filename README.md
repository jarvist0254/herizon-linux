<!-- jeh-hero -->
<div align="center">

# 🐧 Herizon Linux

**Debian 13 Desktop Operating System with Toggleable CPU-Local Offline AI, `Shift+Tab` Terminal Suggestions & GPG-Signed Updates**

[![Download RC3](https://img.shields.io/badge/Download-RC3_(1.2.4.1--rc.3)-0ea5e9?style=for-the-badge&logo=linux&logoColor=white)](https://jehorizon.com/herizon-linux/download/)
[![SourceForge](https://img.shields.io/badge/SourceForge-1%2C239%2B_File_Downloads-f97316?style=for-the-badge&logo=sourceforge&logoColor=white)](https://sourceforge.net/projects/herizon-linux/files/)
[![Releases & Checksums](https://img.shields.io/badge/GitHub_Releases-GPG_%26_SHA256-10b981?style=for-the-badge&logo=github)](https://github.com/jarvist0254/herizon-linux/releases/latest)
[![License: MIT](https://img.shields.io/badge/First--Party_Source-MIT_License-0f172a?style=for-the-badge)](LICENSE)
[![Discord](https://img.shields.io/badge/Discord-JE_Horizon-5865F2?style=for-the-badge&logo=discord&logoColor=white)](https://discord.gg/PtuHZDv5ju)

[**Download ISO**](https://jehorizon.com/herizon-linux/download/) · [**Manual**](https://jehorizon.com/herizon-linux/manual/) · [**Release Notes**](https://jehorizon.com/herizon-linux/release-notes/) · [**RC3 Source (`rc3/`)**](rc3/) · [**RC2 Source (`rc2/`)**](rc2/) · [**Issues**](https://github.com/jarvist0254/herizon-linux/issues)

</div>

---
<!-- /jeh-hero -->

# Herizon Linux

**A free, open source, Debian-based Linux distribution with private AI that runs on your own PC, fully offline.**

Herizon Linux is a Debian 13 desktop with an AI assistant built into the operating system. The assistant can run locally on your CPU without a GPU or internet connection. Network roles and online services use the network.

**[RC3 source](rc3/) · 1.2.4.1-rc.3 · package revision 16** · [RC2 source](rc2/)

This release candidate includes terminal suggestions, local file search and reviewed form filling. Test in a VM or on spare hardware. Back up your data before installing.

![The Herizon Linux XFCE desktop](https://jehorizon.com/herizon-linux/assets/herizon-linux-r11-desktop.png)

**[Download](https://jehorizon.com/herizon-linux/download/)** · [SourceForge](https://sourceforge.net/projects/herizon-linux/files/) · [Torrent and checksums (Releases)](https://github.com/jarvist0254/herizon-linux/releases/latest) · [Website](https://jehorizon.com/herizon-linux/)

## Features

- **Local AI assistant.** Ask for help on your own machine. It works offline, and in Settings you control what it can read or change.
- **Shift+Tab terminal suggestions.** Type a partial command, press Shift+Tab, and see suggested commands, each with an explanation. Nothing runs until you press Enter, and normal Tab completion still works.
- **System-wide search.** One search service is shared by Files, the desktop, the terminal and the assistant. You can exclude any location.
- **Clean XFCE desktop** on a Debian 13 base.
- **Offline essentials plus expansion packs** for office, creative, development, science, cybersecurity and more.
- **Signed, pinned updates** through the native Herizon updater.
- **Roles.** Desktop is the everyday role. *Mothership* and *Sidecar* are **preview** roles: a Mothership coordinates other machines, and Sidecar nodes boot diskless over the network.
- Installs on **BIOS and UEFI** PCs.

## Requirements

| | Minimum |
|---|---|
| CPU | 64-bit x86 (amd64), 2 or more cores. No GPU needed. |
| Memory | 4 GB RAM (8 GB recommended) |
| Disk | 32 GB |
| Install media | 8 GB USB stick, or a virtual machine |

## Install

1. Find the exact RC3 ISO and its matching signed checksums on the [download page](https://jehorizon.com/herizon-linux/download/) or [SourceForge](https://sourceforge.net/projects/herizon-linux/files/). Older GitHub releases contain different builds.
2. Verify it (see below).
3. Confirm the target USB stick can be erased. Write the ISO to it with `dd`, balenaEtcher or Ventoy.
4. Boot from the USB stick, launch **Install Herizon** and choose the **Desktop** role.
5. Remove the USB stick and reboot.

## Verify your download

Use a clean folder containing the ISO and the matching release files: `herizon-release-key.asc`, `SHA256SUMS` and `SHA256SUMS.asc`. On Linux with GnuPG and GNU coreutils, display the key first.

```sh
gpg --show-keys --fingerprint herizon-release-key.asc
```

Compare the full primary fingerprint with the [download page](https://jehorizon.com/herizon-linux/download/). Stop if it differs or you cannot confirm it. Then authenticate the checksum file.

```sh
gpg --import herizon-release-key.asc
gpg --verify SHA256SUMS.asc SHA256SUMS
```

Continue only if GnuPG reports a good signature from the expected key. Check the ISO itself.

```sh
sha256sum --check --ignore-missing SHA256SUMS
```

Require an `OK` line for the exact ISO filename you downloaded. A match for another file is insufficient. Stop on any error or mismatch.

## Source and license

Herizon-owned source in this repository is licensed under the **MIT License** (see [LICENSE](LICENSE)). Third-party components in the image keep their own licenses. See [RC3 source coverage](rc3/) and [RC2 source coverage](rc2/) for build dependencies and exclusions.

## Support

- Issues: [GitHub Issues](https://github.com/jarvist0254/herizon-linux/issues)
- Website: <https://jehorizon.com/herizon-linux/>

Herizon Linux is made by J.E. Herizon LLC, North Carolina, USA.

<!-- jeh-ecosystem-nav -->
---

<div align="center">

### 🧭 Explore the JE Horizon Ecosystem & Open in Microsoft Store

| 🖥️ Multi-GPU & OS | 🪟 Microsoft Store Windows Apps *(Click `🪟 Open in Store` to Launch Store App)* | 🔬 Local-AI Research & Models |
|---|---|---|
| [**Pool Forge** *(Patent Pending)*](https://github.com/jarvist0254/poolforge) · [🪟 Open in Store](https://apps.microsoft.com/detail/9PD4M5KH2TQC?launch=true&mode=full) | [**Qovaryx**](https://jehorizon.com/qovaryx/) ([🪟 Open in Store](https://apps.microsoft.com/detail/9PM4GV91FGFC?launch=true&mode=full)) · [**PyRe GPU**](https://github.com/jarvist0254/pyre-gpu) ([🪟 Open in Store](https://apps.microsoft.com/detail/9MZPG0LSZS31?launch=true&mode=full)) | [**JE Horizon Research Hub**](https://github.com/jarvist0254/research) |
| [**Herizon Linux** *(Debian 13 + Offline AI)*](https://github.com/jarvist0254/herizon-linux) | [**OmniHorizon CRM**](https://github.com/jarvist0254/omnihorizon-crm) ([🪟 Open in Store](https://apps.microsoft.com/detail/9NJSG0QJ7WCF?launch=true&mode=full)) · [**ContractorDesk**](https://github.com/jarvist0254/contractordesk) ([🪟 Open in Store](https://apps.microsoft.com/detail/9NZQV4GSJTJH?launch=true&mode=full)) | [**Hugging Face (`tjarvis91`)**](https://huggingface.co/tjarvis91) |
| [**The Harness & J-Link** *(Patent Pending)*](https://github.com/jarvist0254/the-harness) | [**FilePerch**](https://github.com/jarvist0254/fileperch) ([🪟 Open in Store](https://apps.microsoft.com/detail/9NQXV7HD0MMX?launch=true&mode=full)) · [**CutoverCheck**](https://github.com/jarvist0254/cutovercheck) ([🪟 Open in Store](https://apps.microsoft.com/detail/9MWGM28H0KZC?launch=true&mode=full)) · [**RevLatch**](https://github.com/jarvist0254/revlatch) ([🪟 Open in Store](https://apps.microsoft.com/detail/9MTLXPDK0LLR?launch=true&mode=full)) · [**ScopeStamp**](https://github.com/jarvist0254/scopestamp) ([🪟 Open in Store](https://apps.microsoft.com/detail/9NGKPNG4KC03?launch=true&mode=full)) · [**Wittlet**](https://github.com/jarvist0254/wittlet) ([🪟 Open in Store](https://apps.microsoft.com/detail/9PD8F625136L?launch=true&mode=full)) | [**Qovaryx Archive (`Qovaryx`)**](https://huggingface.co/Qovaryx) · [**Portfolio**](https://jarvist0254.github.io) |

</div>
<!-- /jeh-ecosystem-nav -->
