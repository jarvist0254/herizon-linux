# Server-profile build scope — sidecar node (2026-10-04)

Goal: an installable, headless Herizon server image for the i7-7700/32 GB
sidecar that closes the `MISS` items in SIDECAR_REQUIREMENTS_20261004.md
and fixes the in-guest orchestration FAIL in GUEST_BOOT_20261004.md.

Decisions locked 2026-10-04: live+installer image, headless-only (no Xfce),
Docker runtime. First-boot key injection + sudo replacement still open.

## Package delta (all verified absent from 1.1.0-dev on 2026-10-04)

Add (~25): openssh-server, rsync, samba, nfs-kernel-server, nfs-common,
cifs-utils, smartmontools, nvme-cli, hdparm, ntfs-3g, exfatprogs, e2fsprogs,
docker.io (DECIDE: or podman), avahi-daemon, iputils-ping, dnsutils,
traceroute, wget, ufw, cron, locales, lm-sensors, git, vim, tmux,
build-essential, parted (already), coworker `herizon-sidecar` CLI profile.
Drop for weight: Xfce/LightDM chat autostart (DECIDE: headless-only vs
optional desktop), nine offline pack caches (keep catalog, fetch on demand),
squashfs app payload duplicates. Target: well under 7.2 GB.

## System design

- Installable image (DECIDE: live+installer vs preseeded Debian-installer).
  Live-only and no-persistence are out — they are the current blockers.
- Headless-first: multi-user.target default; SSH enabled + started at boot;
  first-boot provisioning (DECIDE: SSH-on-first-boot with key injection vs
  rancher-style seed file) so peripherals are one-time only.
- Network: DHCP default + documented static-IPv4 profile for the direct
  Cat6 link; Avahi `sidecar.local`; ufw baseline (22 + configured shares only).
- Storage: fstab/systemd-mount drive roles (os/warehouse/scratch/backup);
  Samba share set with a permissions recipe; SMART + scrub timers.
- AI: ship the same 14 outputs + Qwen Q8_0; add hardware probe
  (CPU/ext/RAM/GPU/VRAM/accelerators) with CPU-first selection logging;
  fix: propagate `worker_error` text into acceptance reports — DONE in
  source (`li/os_controller.py`, `li/os_local_models.py`, +1 unit test),
  shipped in diagnostic 1.1.1-dev, guest verdict pending (see
  RESUME_AFTER_RESTART.md). Root-cause the 5/5 DEGRADED before green.
- Agent surface: SSH keys, noninteractive APT, exit codes, journald logs,
  controlled sudo (passwordless default goes away — DECIDE replacement).

## Verify before Rufus (§10 gate, extended)

Boot → net → SSH → storage → shell → heads → central → orchestration →
persistence → reboot → SSH+services return, then snapshot and break things
(kill -9 worker, corrupt a head, drop net, fill disk, surprise reboot).
Every reliability item in checklist §9 gets a dated evidence line.
