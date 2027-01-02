# Herizon Linux RC4 release notes and test record

Published by JE Horizon for the January 2, 2027 release candidate.

| Item | Value |
| --- | --- |
| Version | `1.2.4.1-rc.4` |
| Package revision | `1.2.4.1~rc.4-1` |
| ISO | `Herizon-Linux-by-JE-Horizon-1.2.4.1-rc.4-amd64.iso` |
| Bytes | 6,799,360,000 |
| ISO SHA-256 | `aa38e392bd07b30e7f56365ce215a6d00a14086a27872ec0b19a2bc66e0efb32` |
| Torrent info hash | `14af1596476bc66433724a9bf16c18f41d5a219d` |
| Fresh installation | Debian 13.8, Linux 6.12.124+deb13-amd64, Xfce |

Read the [Audit Engineering investigation of RC3](https://www.audit.engineering/investigations/herizon-linux-rc3?lang=en). The investigation covered RC3. JE Horizon performed the RC4 tests below. Audit Engineering has neither evaluated this build in that report nor endorsed it.

## Changes since RC3 revision 16

- The desktop can keep the password chosen during installation. App Packs show the proposed selection before installation.
- Replies about disk space, RAM, connectivity and the installed system use local information. Chat marks completed model replies as unverified. Use `/trace` to inspect the reported source for the last answer. Some details and older labels can be unavailable.
- You can grant filename search and reading separately. Supported document answers cite excerpts. Check the source before relying on extracted amounts or dates. A document copy refuses an existing destination. Supported actions require a separate decision.
- New accounts start with chat history and completed action receipts off. Disabling a setting leaves existing records in place. Delete chats and receipts separately. Pending or uncertain actions can leave recovery records. Pause blocks assistance while the service can remain running.
- The fresh desktop starts with SSH and Cockpit disabled, an inbound firewall and a dedicated AppArmor profile for the model server. Package updates keep existing policy choices. Check the actual configuration on upgraded machines.

## Verified checks

- RC4 installed and booted offline in a Secure Boot virtual machine with four virtual CPUs, 8 GiB of RAM and an NVMe disk. The installed system matched all 348 tracked files and all four Herizon package versions.
- The image suite passed 759 tests. A separate run of the 389 tests selected for the public source snapshot passed in an isolated RC4 filesystem. A clean offline rebuild on the same system reproduced all four packages and the build manifest byte for byte.
- A signed update from RC3 revision 16 preserved 351 home files and their recorded metadata. The updated guest kept Debian 13.7 and its network settings. A fresh RC4 installation uses Debian 13.8.
- Desktop checks covered offline setup, local chat, approval and cancellation, separate retention controls and deletion, screen locking and the Science App Pack. WSL 2 checks covered a headless update and a separate fresh import from the ISO.

## Known limits

- The small local model can give confident wrong answers. It made mistakes about ice on lakes, lightning and the day and night cycle. Check important answers against a reliable source. Built-in responses and generated text take different paths.
- The 16 hardware and stability requests returned replies and the editor displayed all 16 test keystrokes. Gaps in resource sampling invalidated the continuous stability measurement. We make no claim about sustained performance or long-term reliability.
- Testing used virtual hardware. Physical installation, dual boot, RAID, GPU performance, real microphones, online Voice research and multi-machine deployments remain unverified. The WSL 2 checks covered command-line use only.
- The image viewer may warn about missing thumbnails. LibreOffice may use fallback controls. Opening an image and calculating a result in Calc worked. Optional Debian packages for desktop integration are described in the test report.
- The local WSL 2 test system exceeded its startup deadline on a busy host disk. After a fresh import of the same RC4 filesystem on NVMe, all three cold starts passed the same readiness and health checks. The ISO download does not include the local WSL environment.

## What we tested

### Installation, updates and recovery

The offline QEMU and KVM test used UEFI with Secure Boot, 4 virtual CPUs, 8 GiB RAM, a blank 48 GiB NVMe disk and no network adapter. We completed local account setup, checked the installed source hashes, observed an enforcing model profile and a default drop policy on incoming traffic, and verified disabled remote access on the fresh desktop. Other roles, firmware and storage combinations need their own checks.

The update test used a separate 4 GiB offline guest with RC3 revision 16 and signed local packages. Corrupt inputs were refused, cancelling kept the package state intact and the upgraded guest restarted. Recovery used the original virtual disk with a new writable layer. Back up your system before upgrading. We did not test an automatic downgrade or recovery from a power failure.

The ISO contains 100 changed Debian package versions and eight additional packages relative to the build input, alongside the four Herizon package revisions. See [COMPONENTS.json](COMPONENTS.json) for the inventory. The release includes source snapshots for RC4 and RC3 revision 16. The RC4 archive has SHA-256 `0c64b0872cadf6aaea3a5ecf488a3abe6f3d7370c5b6576ffc305441a70c726b`. Independent reproduction of the ISO remains unverified.

### Assistant and document tests

We reviewed 26 everyday and professional scenarios from the RC3 investigation. Twenty-five met the specific expectations in our fixtures. One remained partial. The three reference tasks for “next week” span two Monday-to-Sunday weeks, so they appeared across two reference dates. RC4 shows the range it used. The task count includes actions and privacy controls and cannot predict accuracy on new questions.

We repeated two service captures, checked 17 reworded questions and changed source facts in fictional documents. Tests included search without content access, revocation, missing totals, changed invoice values, meeting excerpts and an unsent follow-up draft. An installed guest handled actual editor approval and refusal. Other action cases used test adapters. We did not test every file format, device operation or desktop action.

Local-model errors included a misleading explanation of fish beneath ice, an inversion of the speeds of sound and light, and an incorrect French explanation of day and night. A response describing faster local processing omitted hardware and workload limits. A French definition of a computer was vague. Small built-in reference and arithmetic checks also ran before loading the model, while it was present and after an idle unload. These checks cannot identify the original three fast RC3 answers.

### Desktop, privacy and applications

We exercised windows, menus, display resizing, screen lock and unlock, the file manager, text editing, a spreadsheet, an image and a loopback browser page. On a smaller display the chat window could cover its launcher until closed. An early terminal keystroke was missed during startup. Seven published RC3 desktop cases lacked an identifiable target. We left those cases ungraded. This is a functional check with no claim of complete accessibility coverage.

User tests created a chat and a completed receipt separately. Pausing and stopping the service preserved existing records. Deleting the conversation kept the receipt until it too was deleted. These tests concern the assistant controls. Other applications and optional network features have their own storage and traffic.

We installed Science through the graphical chooser and ran an Octave calculation. All ten pack dependency simulations succeeded in that guest. A separate Go installation, launch and removal restored the original package set. Availability depends on the selected pack and configured sources.

If you want thumbnails or native LibreOffice controls, Debian provides [Tumbler](https://packages.debian.org/trixie/xfce/tumbler) and [LibreOffice GTK integration](https://packages.debian.org/trixie/amd64/libreoffice-gtk3). With working Debian repositories, review the proposed changes before accepting them. Tumbler can cache thumbnails. We simulated dependency resolution and verified four package files against signed indexes. We did not verify the resulting interface after installation.

```sh
sudo apt update
sudo apt install --no-install-recommends tumbler libreoffice-gtk3
```

### Timing and WSL 2

The shorter VM exercise included three minutes idle, six hardware prompts, ten prompts over a scheduled 15-minute window and five minutes for recovery. Six replies used the local model and ten used built-in paths. In 16 pairs of screenshots, each letter appeared by the first image. The median upper bound was 183 ms, including the simulated key hold and capture overhead. The log missed 57 nominal samples and reached a 17.712-second gap against a three-second limit. The sampler reported an incomplete run. We have no continuous CPU or stability result and did not run the eight-hour test.

The WSL 2 update and fresh import covered installed versions, all 348 tracked files, command-line use, local responses and media checks. A rapid restart initially reached the service manager before it was ready. Three later cold starts passed with readiness checks. A further series logged two successful starts and a nonzero result on the third health check. The third check did not log the exact failing condition. A separate cold start on the busy disk took more than a minute for the service sockets to appear, then reached a healthy state with zero failed units. After a fresh import of the same RC4 filesystem on NVMe, three consecutive cold starts reached running status with no failed units, verified the packages and returned a local answer as an ordinary user. Each complete check took between 1.88 and 3.58 seconds. A separate cold launch opened chat directly as the same user. These timings apply to this host only. The local WSL test environment shares the Windows WSL kernel. It does not establish a graphical, firmware or hardware result.

## Verification

Compare the key fingerprint with a separately trusted copy before using the detached signature. Verify the manifest first, then check the digest of each downloaded file. The ISO signing fingerprint is `E7C4 E1E6 E2F7 CB16 18C5 D067 215F 2D49 7528 14B2`. The package repository uses a separate key. See the [download and verification page](https://jehorizon.com/herizon-linux/download/).
