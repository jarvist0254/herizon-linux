# FilePerch (Windows File Intelligence) — Master Product & Engineering Roadmap

**Document Location:** E:\file perch road map.md  
**Date:** September 11, 2026  
**Status:** In Active Execution  
**Project Path:** E:\WindowsFileIntelligence  
**Publisher:** J.E. Herizon LLC (DBA JE Horizon)  

---

## 1. Vision & Commercial Repositioning

### From 'Local File Finder' to 'Sovereign Storage Operator'
* **The Fatal Flaw of Pure Search**: voidtools Everything is already free, instantaneous, and ubiquitous on Windows. WizTree is already free for visual disk space breakdown. A tool that only offers search and read-only reports cannot justify a .99– commercial price point.
* **The PyRe Lesson**: PyRe succeeded because it is an **active execution harness with safety guardrails**—it controls Python workloads, routes compute, prevents VRAM OOMs, and produces durable receipts.
* **The FilePerch Value Proposition**: FilePerch is the **Sovereign Storage Operator for Windows**. It not only finds what you remember across all your drives without cloud leakage, but it also **solves the storage crisis**: safely cleaning massive developer/creator build caches, deduping gigabytes without breaking paths, and shuttling project archives between fast NVMe tiers and cold storage with cryptographic verification.

---

## 2. Core Operational Pillars & Problem-Solution Matrix

| Problem on Windows Workstations | Why Free Tools Fail | FilePerch Solution | Status |
| :--- | :--- | :--- | :--- |
| **Search breaks when Everything is closed or in another session** | `es.exe` throws `Error 8: Everything IPC not found`. | **Dual-Engine Hybrid Search**: Live IPC first, transparent instant fallback to atomic `.MANIFEST.paths.txt` snapshots. | **Completed & Verified** |
| **Fast NVMe fills up with dead caches (`node_modules`, `pycache`, `target`, `build`)** | Deleting manually is slow; PC Cleaners break Windows and install malware. | **Safe Reclaim (Trash Engine)**: 9-dimensional adversarial preservation framework identifying stale caches with Recycle Bin safety. | **Completed & Verified** |
| **Duplicate media and project sprawl across multiple drives** | Free dedupers either do dumb deletions or fail to preserve links. | **Byte-Exact Deduplication with Read-Only Safety**: Reclaim space on NTFS without breaking file paths. | **Integrated** |
| **Shuttling completed projects to cold storage is terrifying** | Windows Explorer copy-paste fails silently or drops timestamps/permissions. | **Verified Archive & Shuttle Worker**: Checkpointable sequential copy worker with SHA-256 receipts and `POINTER_ARCHIVED.txt` markers. | **Integrated** |
| **Ambiguous or natural-language file requests** | Everything requires rigid regex/glob syntax; Windows Search is bloated. | **Offline BGE-Small RAG + Content Snooping**: Match files by intent, date, size, and snippet previews. | **Active & Grounded** |
| **Storage questions ("What consumed 40 GB on E: this week?")** | Requires manual terminal scripts and disk audits. | **Local Conversational Assistant**: Bounded non-hallucinating storage chat powered by `wfi_chat.py` with quick topic chips. | **Completed & Verified** |

---

## 3. Implementation Deliverables (Sprint Execution)

### Phase 1: Dual-Engine Resiliency & Search Robustness (COMPLETED)
1. [x] **Manifest Reader Engine**: Added atomic streaming reader in `wfi_everything.py` that reads `.MANIFEST.paths.txt` directly when `es.exe` fails or IPC is disconnected.
2. [x] **Provenance Badging**: Results explicitly display Live Index (`Everything`) or Manifest Snapshot (`Manifest index`).
3. [x] **Smoke Search Pass**: Verified `python wfi_qt_app.py --smoke-search "manifest index"` runs cleanly and exits with code 0 under neural semantic ranking.

### Phase 2: Safe Reclaim (Developer & Cache Cleaner) in GUI (COMPLETED)
1. [x] **Connect `wfi_trash.py` to PySide6 Shell**: Added a dedicated **"Safe Reclaim"** tab to the navigation sidebar in `wfi_qt_app.py`.
2. [x] **Review Table**: Displays path, stale category, size, age, files, and risk-dimension safety score (0-9).
3. [x] **9-Dimension Audit Panel**: Selecting a row displays live pass/fail details across all 9 adversarial preservation dimensions.
4. [x] **Guarded Action**: Moving reviewed safe candidates to the Windows Recycle Bin using `send2trash` with confirmation dialogs.

### Phase 3: Conversational Storage Assistant in GUI (COMPLETED)
1. [x] **Connect `wfi_chat.py` to PySide6 Shell**: Added an **"Assistant"** tab to the navigation sidebar in `wfi_qt_app.py`.
2. [x] **Interactive Chat Component**: Clean message transcript, input box, and quick-prompt chips ("Explain drives", "Explain manifests", "Explain reclaim", "Search tips", "Explain duplicates", "Storage hardware").
3. [x] **Live System Context Injection**: Real-time mountpoint metrics and manifest index state passed dynamically to `ChatContext`.

### Phase 4: Product Identity & PyCharm Project Sync (COMPLETED)
1. [x] **Brand Alignment**: Updated `wfi_product.py` and UI strings to **FilePerch** ("Sovereign Storage Operator for Windows").
2. [x] **PyCharm Project Registration**: Verified module attachment in `.idea/modules.xml` / `windows-file-intelligence.iml` pointing directly to `E:\WindowsFileIntelligence`.
3. [x] **Startup Diagnostics Check**: Verified `python wfi_qt_app.py --check` reports status `ready` across all 5 operational drives.

---

## 4. Verification & Testing Milestones
* [x] **Baseline test suite passing**: 224 / 224 unit tests.
* [x] **Resilient search tests**: Manifest query parser and IPC failure simulation fallback passed (`test_wfi_everything.py`).
* [x] **Safe Reclaim GUI tests**: Table population, 9-dimension inspection, and scan actions passed (`test_wfi_qt_app.py`).
* [x] **Assistant GUI tests**: Chat query execution and transcript updates passed (`test_wfi_qt_app.py`).
* [x] **Expanded full test suite**: **228 / 228 passing tests** in 25.16s (`pytest tests`).
