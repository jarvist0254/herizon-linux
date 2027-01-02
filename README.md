# Herizon Linux

Herizon Linux is a Debian 13 desktop with an Xfce interface and a local assistant. This repository describes the `1.2.4.1-rc.4` release candidate and Debian package revision 1, `1.2.4.1~rc.4-1`.

[Website](https://jehorizon.com/herizon-linux/) · [Downloads and verification](https://jehorizon.com/herizon-linux/download/) · [Manual](https://jehorizon.com/herizon-linux/manual/) · [Release notes](https://jehorizon.com/herizon-linux/release-notes/) · [RC4 source](rc4/source/) · [RC4 test record](rc4/TESTS.md)

## What is included

- **Local assistance.** Chat can work without internet or a cloud account when its local service and model are available. Other applications, updates and optional Voice features may use the network.
- **Answer transparency.** Free-form answers can be wrong. Desktop chat labels completed local-model replies as unverified. Older saved messages may not show the label. Other answers may come from built-in helpers, the manual or document routes. Check important information and generated code. Use `/trace` to inspect the most recently reported answer source when details are available.
- **Document permissions.** Grant filename search and text reading separately for supported text files. Review cited excerpts and separately approve supported document actions. Native system search has its own scope.
- **Terminal suggestions.** In a configured interactive Bash shell, `Shift+Tab` offers insertion-only suggestions. Review the inserted command before pressing Enter. Standard Tab completion remains available.
- **App Packs.** Review Office, Creative, Development, Science and Cybersecurity selections before installation. Some packs need additional inputs or network access.
- **Desktop and roles.** The Desktop role provides the Xfce environment. Mothership and Sidecar are preview roles that require separate network, enrollment, authorization and hardware checks.
- **Installation and updates.** The installer offers BIOS and UEFI paths. Use signed package sources and review proposed changes before updating.

Voice availability depends on devices, permissions, installed components and configuration. Optional online research can send a selected query to an external service. Review the destination and query before an online action.

## Install or update

Back up important files and verify the backup before installing or updating. Review the [download page](https://jehorizon.com/herizon-linux/download/) and [update guide](https://jehorizon.com/herizon-linux/download/updates/) for the exact files and supported starting version. Test on a virtual machine or spare hardware first, and check compatibility with the target machine.

The RC4 installation image is based on Debian 13.8. Herizon package updates do not replace an existing Debian base. In one isolated RC3 desktop update test, the base remained Debian 13.7 and the existing SSH policy remained enabled, with password authentication allowed. Fresh RC4 media disables SSH and Cockpit by default and includes an inbound firewall policy. Review active listeners, firewall rules and saved privacy settings on an updated system before connecting it to an untrusted network.

## Verify a download

Obtain the ISO and matching `herizon-release-key.asc`, `SHA256SUMS` and `SHA256SUMS.asc` for the same release. On Linux with GnuPG and GNU coreutils, inspect the key fingerprint.

```sh
gpg --show-keys --fingerprint herizon-release-key.asc
```

Compare the full primary fingerprint with the [download page](https://jehorizon.com/herizon-linux/download/). Stop if it differs or cannot be confirmed. Authenticate the checksum file and then check the ISO.

```sh
gpg --import herizon-release-key.asc
gpg --verify SHA256SUMS.asc SHA256SUMS
sha256sum --check --ignore-missing SHA256SUMS
```

Require a good signature from the expected key and an `OK` line for the exact ISO filename. Stop on an error or mismatch. Check the release download details for current image size and suitable install media.

## Tests and independent review

The [RC4 test record](rc4/TESTS.md) describes the checked build, configurations, observations and remaining limits. Hardware compatibility, upgrades, recovery, voice and sustained workloads depend on the specific system and test. Mothership and Sidecar remain previews.

The independent [Audit Engineering investigation](https://www.audit.engineering/investigations/herizon-linux-rc3?lang=en) assessed RC3. It is not an RC4 assessment or endorsement.

## Source and support

Herizon-owned source is available under the [MIT License](LICENSE). Third-party components retain their own licenses. See [RC4 source](rc4/source/), [RC3 source](rc3/) and [RC2 source](rc2/) for the corresponding source and its scope. The project discloses its development use of generative AI in [AI_USAGE.md](AI_USAGE.md).

Report a problem through [GitHub Issues](https://github.com/jarvist0254/herizon-linux/issues). Include the version and machine or virtual-machine configuration, and omit passwords and personal data.

Herizon Linux is made by J.E. Herizon LLC in North Carolina, USA.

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
