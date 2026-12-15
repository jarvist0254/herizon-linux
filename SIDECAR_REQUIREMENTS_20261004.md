# Herizon sidecar/server requirements — i7-7700 gate (2026-10-04)

Target node: Kaby Lake i7-7700, 32 GB RAM, no useful dGPU. Role: headless
sidecar over direct Cat6 to the workstation + warehouse storage. Nothing
below touches bare metal until the VM acceptance gate (§10) passes.

Status key (all measured against 1.1.0-dev evidence, 2026-10-04):
`HAVE` in image · `MISS` absent · `UNTESTED` present but never booted ·
`CONFLICT` clashes with current design. Package facts from
`vm-lab/releases/1.1.0-dev/packages.tsv` (736 pkgs, kernel 6.12.111).

## 1. Core OS / boot

- [ ] Lightweight Debian base — `CONFLICT`: image is 7,245,342,720 bytes
- [ ] x86-64 with Kaby Lake / i7-7700 floor — `HAVE` kernel, `UNTESTED` compat
- [ ] UEFI boot — `HAVE` (guest-booted 2026-10-04, see verification-results/GUEST_BOOT_20261004.md)
- [ ] Clean install from Rufus-written USB — `MISS` (live-only by design, no installer)
- [ ] SATA/AHCI + NVMe support — `UNTESTED`
- [ ] Partitioning, filesystems, persistent mounts — `MISS` (no persistence by design)
- [ ] Clean reboot/shutdown, no manual recovery — `UNTESTED`
- [ ] Runs without dGPU/NPU/AI accelerator — `UNTESTED`
- [ ] Headless boot, no keyboard/mouse/monitor — `MISS` (LightDM autologin + chat autostart; no headless target)

## 2. Networking / sidecar

- [ ] Ethernet auto-detect + DHCP — `HAVE` network-manager 1.52.1, `UNTESTED`
- [ ] Static IPv4 for direct Cat6 — `UNTESTED`
- [ ] SSH server included or trivially enabled — `MISS` (no openssh-*;
      packs cache has openssh-client only, no server)
- [ ] SSH starts at boot — `MISS`
- [ ] SSH public-key auth — `MISS`
- [ ] Hostname config/discovery — `HAVE` herizon-os, `UNTESTED`
- [ ] SCP/SFTP — `MISS`
- [ ] rsync — `MISS`
- [ ] SMB/Samba shares — `MISS`
- [ ] NFS (server + client) — `MISS`
- [ ] Network config survives reboot — `UNTESTED`
- [ ] Firewall allowing pinned-down management/services — `MISS` (no nftables/ufw)
- [ ] mDNS/Avahi (`sidecar.local`) — `MISS`
- [ ] Diagnostics: ping `MISS` (no iputils-ping) · ip/ss `HAVE` (iproute2) ·
      traceroute `MISS` · dig `MISS` · curl `HAVE` · wget `MISS`

## 3. Remote administration

- [ ] Power → boot → net → SSH → AI/services → workstation connects — `UNTESTED`
- [ ] SSH-on-first-boot / headless provisioning as distro capability — `MISS`

## 4. AI architecture validation

- [ ] Each head independently — `HAVE` (container-tested, 12 classifiers + grounded + route)
- [ ] Central 0.6B model independently — `HAVE` (CPU probe 3.9 s, RSS ~972 MB)
- [ ] Router/orchestration heads↔central — dev suite `HAVE`, in-guest **FAIL 5/5**
      (head-worker DEGRADED; solo Qwen + in-process heads pass; see GUEST_BOOT_20261004.md).
      Fix implemented in source (error text now surfaces; 17 unit tests green)
      and baked into diagnostic 1.1.1-dev — guest retest pending post-restart.
- [ ] Multiple heads concurrently — `UNTESTED`
- [ ] CPU-only inference — `HAVE`
- [ ] AVX2 where runtime supports — `UNTESTED`
- [ ] Quantized inference — `HAVE` (Q8_0 GGUF)
- [ ] Graceful fallback without CUDA/ROCm/NPU — `HAVE`
- [ ] Model init failure never crashes OS — `UNTESTED`
- [ ] Head crash/restart — `UNTESTED`
- [ ] Memory released on unload — `UNTESTED`
- [ ] Persistent config/state — `HAVE` (state dir; note: live session resets)
- [ ] Shell integration — `HAVE`
- [ ] Code-wrapper integration — `HAVE`
- [ ] AI optional: OS/net/storage/SSH fully work with all models dead — `HAVE`
      (container-tested; guest-level retest required)

## 5. Resource management

- [ ] Hardware probe before load (CPU, extensions, cores, RAM, GPU/VRAM,
      storage, accelerators) + adaptive selection, e.g. AVX2 + 32 GB + no
      CUDA → CPU inference, no CUDA-wait — `MISS`
- [ ] Cold-boot RAM · idle RAM · per-head RAM · central-model RAM ·
      CPU% · load time · first-token latency · tok/s · concurrent-head
      perf · swap · CPU temp · power — all `UNTESTED`
- [ ] lm-sensors — `MISS`

## 6. Storage / warehouse

- [ ] smartmontools (SMART + self-tests + health) — `MISS`
- [ ] lsblk/blkid `HAVE` (util-linux) · fdisk `MISS` · parted `HAVE`
- [ ] ext4 minimum — `HAVE` kernel; `CONFLICT`-adjacent: e2fsprogs `MISS`
      (no mkfs/fsck.ext4 in image)
- [ ] NTFS read/write — `MISS` · exFAT — `MISS` · dosfstools `HAVE`
- [ ] Automatic/persistent secondary-drive mounting — `MISS`
- [ ] Disk temperature monitoring — `MISS`
- [ ] Samba shares + sane Windows↔Linux permissions — `MISS`
- [ ] Drive roles: OS / warehouse / scratch / backup — `MISS` (design gap)
- [ ] Inspect existing desktop HDD + 2014 WD Blue 500 GB non-destructively — `UNTESTED`

## 7. Containers / background workloads

- [ ] Docker or Podman — `MISS` · Compose orchestration — `MISS`
- [ ] systemd services + timers — `HAVE` systemd 257 (cron `MISS`)
- [ ] Git — `MISS` · Python — `HAVE` 3.13 · build tooling — `MISS`
- [ ] Databases / background workers — `MISS` (hosts capable, nothing bundled)
- [ ] Logging + rotation — `HAVE` (journald)

## 8. Agent friendliness (SSH agent ops, no GUI automation)

- [ ] SSH in + full CLI administration — `MISS` (no server)
- [ ] Standard paths, sane shell, noninteractive APT, exit codes — `HAVE`
- [ ] Logs outside custom UI — `HAVE` · controlled sudo — `HAVE`
      (passwordless: convenient, insecure default — revisit for server role)
- [ ] SSH keys · Git · Python · shell tools · scriptable services —
      keys `MISS`, Git `MISS`, rest `HAVE`

## 9. Reliability / recovery (degrade, never collapse)

- [ ] All `UNTESTED`: hard service kill · AI OOM · net drop/reconnect ·
      disk missing · corrupt model/config · missing head · failed package op ·
      surprise reboot · full filesystem · boot storm · repeated reboots
- [ ] Broken head reads "head unavailable", machine still boots — `UNTESTED`

## 10. VM acceptance gate (before Rufus)

- [ ] Boot → network → SSH → storage → shell → heads → central →
      orchestration → persistence → reboot → SSH + services return — `UNTESTED`
- [ ] Snapshot, then deliberately break things — `UNTESTED`

## Headline gaps for the next build

1. No SSH, no installer, no persistence — the three load-bearing server
   requirements are absent by design, not by oversight.
2. No Samba/NFS/rsync, no smartmontools, no NTFS/exFAT, no containers,
   no firewall, no Avahi — the warehouse/sidecar stack is ~90% missing, and
   the offline pack cache cannot fill it (checked 2026-10-04: cache holds
   git/vim/wget/openssh-client/ufw only; no server, Samba, NFS, Docker,
   SMART, or rsync). The next build needs network fetches for ~20 packages.
3. No ping, no e2fsprogs, no locales in a Debian image — base-tooling holes
   worth fixing regardless of role.
4. 7.2 GB is not lightweight; a server-profile build should shed the desktop
   weight (Xfce, packs cache) or justify it.
5. AI layer is the most guest-ready part (§4 mostly `HAVE`); the OS around it
   is what needs building.
