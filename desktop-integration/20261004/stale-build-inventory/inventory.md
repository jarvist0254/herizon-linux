# Herizon stale build and VirtualBox inventory

Inventory time: 2026-10-04T12:38:21Z. Read-only; no VM or ISO was changed.

## Build comparison

The newest known ISO at inventory time is `1.1.0-dev` at the absolute path below. It has no registered VM references. Root reports a later r3 qualification-code build is in progress and is expected to replace it; this inventory does not claim that pending build exists.

- ISO: `E:\JE_Horizon\herizon-linux\desktop-integration\20261004\iso-r2\herizon-os-1.1.0-dev-amd64.iso`
- Output directory: `E:\JE_Horizon\herizon-linux\desktop-integration\20261004\iso-r2`
- Receipt: `E:\JE_Horizon\herizon-linux\desktop-integration\20261004\iso-r2\build-receipt.json`
- Receipt and independently observed SHA-256: `24eea7eaf799dbc7823588c41277a747fb0884b6af0d2e84f1e831ebb0af5340`
- Built: `2026-10-04T12:26:38.878820+00:00`

The Herizon release VMs below attach older ISO outputs (1.0, 1.0.1-dev, or 1.0.2-dev r2/r3); none references the newest known 1.1.0-dev ISO. The two `hz049-*` project test VMs are separate from those release builds. Every identified VM is `poweroff` according to the recorded `VBoxManage showvminfo <UUID> --machinereadable` observation. ISO presence and VM power state do not prove guest boot.

## Registered project VMs

| Name | UUID | State | Config path | Attached media |
|---|---|---|---|---|
| hz049-probe | `add0e779-02f5-4b39-8336-c7690f09d5dc` | poweroff | `E:\JE_Horizon\herizon-linux\vm-lab\hz049-probe\hz049-probe.vbox` | none attached |
| hz049-d13 | `d64e13bb-647b-41c2-abf8-251fed9b6b31` | poweroff | `E:\JE_Horizon\herizon-linux\vm-lab\hz049-d13\hz049-d13.vbox` | disk `E:\JE_Horizon\herizon-linux\vm-lab\hz049-d13.vdi` (medium `57e9bd3b-b76e-48f3-a37a-c4433233b380`); dvd `E:\JE_Horizon\herizon-linux\vm-lab\debian-13.7.0-amd64-netinst.iso` (medium `20fb2039-e659-4455-83fe-ff562a197c3f`) |
| herizon-live-vm | `9884aa0f-e5eb-40e7-b7bc-623ecfc171d9` | poweroff | `E:\JE_Horizon\herizon-linux\vm-lab\herizon-live-vm\herizon-live-vm.vbox` | dvd `E:\JE_Horizon\herizon-linux\vm-lab\herizon-os-1.0-amd64.iso` (medium `64f155be-8759-49fb-a72e-fdf299beb1e5`) |
| herizon-offline-bios-fcb394e0b8 | `0b9dc7ef-498b-4907-855c-1522b3ac252e` | poweroff | `E:\JE_Horizon\herizon-linux\milestone-evidence\20261003-offline\bios-final\vm\herizon-offline-bios-fcb394e0b8\herizon-offline-bios-fcb394e0b8.vbox` | dvd `E:\JE_Horizon\herizon-linux\vm-lab\offline-20261003-r5\herizon-os-1.0.1-dev-amd64.iso` (medium `bf43aa48-8942-4b77-9534-20cc138925b7`) |
| herizon-offline-efi-bc72ee7c71 | `5424bc8f-ba0b-4652-9491-f6c59585b5e3` | poweroff | `E:\JE_Horizon\herizon-linux\milestone-evidence\20261003-offline\efi-final\vm\herizon-offline-efi-bc72ee7c71\herizon-offline-efi-bc72ee7c71.vbox` | dvd `E:\JE_Horizon\herizon-linux\vm-lab\offline-20261003-r5\herizon-os-1.0.1-dev-amd64.iso` (medium `bf43aa48-8942-4b77-9534-20cc138925b7`) |
| herizon-ai-bios-df62680a84 | `a989d750-3efb-4808-bcde-68cd513ed23f` | poweroff | `E:\JE_Horizon\herizon-linux\vm-lab\releases\1.0.2-dev-r2\machines\herizon-ai-bios-df62680a84\herizon-ai-bios-df62680a84.vbox` | dvd `E:\JE_Horizon\herizon-linux\vm-lab\releases\1.0.2-dev-r2\herizon-os-1.0.2-dev-amd64.iso` (medium `f43153db-6665-4454-b397-a2c2b6e9d45d`) |
| herizon-ai-efi-4b245d880f | `a7425c66-7b04-43d7-9316-30f77406f3a4` | poweroff | `E:\JE_Horizon\herizon-linux\vm-lab\releases\1.0.2-dev-r2\machines\herizon-ai-efi-4b245d880f\herizon-ai-efi-4b245d880f.vbox` | dvd `E:\JE_Horizon\herizon-linux\vm-lab\releases\1.0.2-dev-r2\herizon-os-1.0.2-dev-amd64.iso` (medium `f43153db-6665-4454-b397-a2c2b6e9d45d`) |
| herizon-ai-bios-7cf223e0d8 | `b36a1c4f-216a-4f82-9deb-ca74e77ff4a4` | poweroff | `E:\JE_Horizon\herizon-linux\vm-lab\releases\1.0.2-dev-r3\machines\herizon-ai-bios-7cf223e0d8\herizon-ai-bios-7cf223e0d8.vbox` | dvd `E:\JE_Horizon\herizon-linux\vm-lab\releases\1.0.2-dev-r3\herizon-os-1.0.2-dev-amd64.iso` (medium `a26f244a-57ad-43ed-b3ef-f89cc7287603`) |

## ISO outputs and receipts

| Version / build | Output directory | Artifact | Built | Receipt SHA-256 | Observed file SHA-256 | Registered VM references |
|---|---|---|---|---|---|---|
| Herizon OS 1.0 Live Developer Beta | `E:\JE_Horizon\herizon-linux\vm-lab` | `E:\JE_Horizon\herizon-linux\vm-lab\herizon-os-1.0-amd64.iso` (289406976 bytes) | 2026-10-03T23:01:39Z | `fe6b3a02608064e38558429d3e11a9676ec82f67abcbc050f55db5dc382453d0` | `fe6b3a02608064e38558429d3e11a9676ec82f67abcbc050f55db5dc382453d0` (match) | herizon-live-vm |
| 1.0.1-dev | `E:\JE_Horizon\herizon-linux\vm-lab\offline-20261003` | `E:\JE_Horizon\herizon-linux\vm-lab\offline-20261003\herizon-os-1.0.1-dev-amd64.iso` (283115520 bytes) | 2026-10-04T00:41:21.805644+00:00 | `66dacef12a037149344f07b5348889e47f49d1ef938e954a5e5897692ed77e3d` | `66dacef12a037149344f07b5348889e47f49d1ef938e954a5e5897692ed77e3d` (match) | none |
| 1.0.1-dev | `E:\JE_Horizon\herizon-linux\vm-lab\offline-20261003-r2` | `E:\JE_Horizon\herizon-linux\vm-lab\offline-20261003-r2\herizon-os-1.0.1-dev-amd64.iso` (283115520 bytes) | 2026-10-04T00:46:20.837902+00:00 | `a7c63adde8582cca63613069aa3a1ef330df5b4ec58d6169cc4f72726a0111f4` | `a7c63adde8582cca63613069aa3a1ef330df5b4ec58d6169cc4f72726a0111f4` (match) | none |
| 1.0.1-dev | `E:\JE_Horizon\herizon-linux\vm-lab\offline-20261003-r3` | `E:\JE_Horizon\herizon-linux\vm-lab\offline-20261003-r3\herizon-os-1.0.1-dev-amd64.iso` (283115520 bytes) | 2026-10-04T00:50:36.633867+00:00 | `076ae8e4d635f6af60316c8aed5d22850c0da8f36b13fc9ad435b5c8d6e65af6` | `076ae8e4d635f6af60316c8aed5d22850c0da8f36b13fc9ad435b5c8d6e65af6` (match) | none |
| 1.0.1-dev | `E:\JE_Horizon\herizon-linux\vm-lab\offline-20261003-r4` | `E:\JE_Horizon\herizon-linux\vm-lab\offline-20261003-r4\herizon-os-1.0.1-dev-amd64.iso` (283115520 bytes) | 2026-10-04T00:52:07.500133+00:00 | `f5c8fe950b198ab9fc9906688f69e7690151c80cc66f83bb3fd26b8a5c8a83fb` | `f5c8fe950b198ab9fc9906688f69e7690151c80cc66f83bb3fd26b8a5c8a83fb` (match) | none |
| 1.0.1-dev | `E:\JE_Horizon\herizon-linux\vm-lab\offline-20261003-r5` | `E:\JE_Horizon\herizon-linux\vm-lab\offline-20261003-r5\herizon-os-1.0.1-dev-amd64.iso` (283115520 bytes) | 2026-10-04T00:57:34.739641+00:00 | `de6d857f3313c972734ef705b42a8e2044d67dd215696d526d05ec9e1843326e` | `de6d857f3313c972734ef705b42a8e2044d67dd215696d526d05ec9e1843326e` (match) | herizon-offline-bios-fcb394e0b8, herizon-offline-efi-bc72ee7c71 |
| 1.0.1-dev | `E:\JE_Horizon\herizon-linux\vm-lab\releases\1.0.1-dev` | `E:\JE_Horizon\herizon-linux\vm-lab\releases\1.0.1-dev\herizon-os-1.0.1-dev-amd64.iso` (283115520 bytes) | 2026-10-04T00:57:34.739641+00:00 | `de6d857f3313c972734ef705b42a8e2044d67dd215696d526d05ec9e1843326e` | `de6d857f3313c972734ef705b42a8e2044d67dd215696d526d05ec9e1843326e` (match) | none |
| 1.0.2-dev | `E:\JE_Horizon\herizon-linux\vm-lab\releases\1.0.2-dev-r2` | `E:\JE_Horizon\herizon-linux\vm-lab\releases\1.0.2-dev-r2\herizon-os-1.0.2-dev-amd64.iso` (1326448640 bytes) | 2026-10-04T09:49:56.937768+00:00 | `6b197aa09d67083b8d8d432743e6a8f7109002602efde767b71018aef9461d8f` | `6b197aa09d67083b8d8d432743e6a8f7109002602efde767b71018aef9461d8f` (match) | herizon-ai-bios-df62680a84, herizon-ai-efi-4b245d880f |
| 1.0.2-dev | `E:\JE_Horizon\herizon-linux\vm-lab\releases\1.0.2-dev-r3` | `E:\JE_Horizon\herizon-linux\vm-lab\releases\1.0.2-dev-r3\herizon-os-1.0.2-dev-amd64.iso` (1326448640 bytes) | 2026-10-04T09:58:40.913401+00:00 | `165f27de7e62ed09a6d12c2a8ff1e8e80269fd8f3b1747f5e56a58b63d5fde0e` | `165f27de7e62ed09a6d12c2a8ff1e8e80269fd8f3b1747f5e56a58b63d5fde0e` (match) | herizon-ai-bios-7cf223e0d8 |
| 1.1.0-dev | `E:\JE_Horizon\herizon-linux\desktop-integration\20261004\iso-r2` | `E:\JE_Horizon\herizon-linux\desktop-integration\20261004\iso-r2\herizon-os-1.1.0-dev-amd64.iso` (7245342720 bytes) | 2026-10-04T12:26:38.878820+00:00 | `24eea7eaf799dbc7823588c41277a747fb0884b6af0d2e84f1e831ebb0af5340` | `24eea7eaf799dbc7823588c41277a747fb0884b6af0d2e84f1e831ebb0af5340` (match) | none |

## Inaccessible VirtualBox registry entries

Three entries appeared as `<inaccessible>` in `VBoxManage list vms`. Only each `MachineEntry` UUID, name, and config-path fields were read from `C:\Users\user\.VirtualBox\VirtualBox.xml`. None of their config paths is within the Herizon project roots, so none is classified as Herizon; no `showvminfo` or media query was made for them.

## Scope and cleanup status

This is inventory evidence only. No VM was started or stopped; no VM was unregistered; no file was deleted, moved, zipped, or archived. Root will handle identified powered-off registrations after the newer build is available.
