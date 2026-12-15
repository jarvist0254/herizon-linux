# Herizon project entry point

Current Linux: [START_HERE](<E:/JE_Horizon/herizon-linux/docs/START_HERE.md>); [status](<E:/JE_Horizon/herizon-linux/docs/HERIZON_CURRENT_STATUS.md>); [root handoff](<E:/JE_Horizon/herizon-linux/docs/HERIZON_AGENT_HANDOFF.md>); [approved vision](<E:/JE_Horizon/herizon-linux/docs/HERIZON_VISION.md>); [portfolio handoff](<E:/tmp/herizon-100-sprint-20261007/root/active-goal/builder-readiness/docs-portfolio-reconciliation-2019/PORTFOLIO_HANDOFF.md>).

**Current checkpoint:** release goal PAUSED; product release OPEN / not ready; installed acceptance 6/40, blind visual approvals 0/2. Source `8f56d25` has 251 shipping ABI tests, while the guests remain on older ISO `04d860`; source tests do not establish installed acceptance.

## Historical umbrella index

The umbrella index below is retained for historical navigation. Verify old paths and counts before relying on them.

The original dated project/IDE index is preserved below. Its paths and counts are historical; this refresh did not reconfigure any IDE or unrelated project.

# JE Horizon PyCharm project index

**PyCharm project name:** `JE_horizon`  
**Umbrella working tree:** `E:\python_gpu\jarvis_staging\20260907\herizon-hz001-014-source`  
**Tree-completion checkpoint:** September 7, 2026

This is the single PyCharm control workspace for the JE Horizon portfolio. It
attaches seven current product/platform modules alongside the umbrella without
physically copying large repositories, models, runtime state, credentials,
databases, caches, or build outputs into this Git worktree.

## PyCharm tree — complete source-root coverage

**September 7 Linux navigation amendment:** the IDE now also registers a dedicated
`herizon-linux` module rooted at `docs/herizon-linux`. Its
historical `PLAN.md` navigation is superseded by the
[current Linux roadmap](<E:/JE_Horizon/herizon-linux/docs/HERIZON_COMPLETION_ROADMAP.md>). The separately attached
`avatar` module points to `E:\python_gpu\Avatar`. The earlier eight-module count
below is a historical checkpoint; with these two additions the configured tree
contains ten modules. Linux image implementation remains a separate activation.

| PyCharm module | Source root | Role | Current authority |
|---|---|---|---|
| `je-horizon-umbrella` | this worktree | Cross-project roadmap, Herizon implementation, acceptance evidence, and Linux planning | **Implementation/document authority** |
| `local-intelligence` | `E:\python_gpu\local_ai_farm` | Live/deployed Local Intelligence source and runtime-adjacent state | **Runtime observation/deployment copy; not the sole implementation authority** |
| `qovaryx` | `E:\vfai-x_3.5_9b` | Qovaryx product source | Product-owned source |
| `contractor-platform` | `E:\Lead_rescue` | JE Horizon contractor product | Product-owned source |
| `windows-file-intelligence` | `E:\WindowsFileIntelligence` | Windows File Intelligence | Product-owned source |
| `jehorizon-web` | `E:\jehorizon-llc` | Public company and product website | Site-owned source |
| `python-gpu-platform` | curated roots under `E:\python_gpu` | True CPU/GPU Python execution components and measured acceleration documentation | Platform-owned source; bounded CPU/GPU parity freshly observed, full performance matrix not rerun |
| `pyre-gpu` | `E:\python-gpu-maximize` | Installable conservative CPU/GPU runner, allocation, checkpoint/resume and warm-state service | Product-owned source; 121 CPU-only tests pass, current lint has 14 issues, real GPU workload acceptance not rerun through PyRe |

The first row is the umbrella module. The following seven rows are the attached
product/platform modules the owner requested. `E:\python_gpu\factory_control` remains
a protected external dependency and execution boundary; it is documented but
is not absorbed into this project tree.

The prior PyCharm modules named `feedstore`, `gyp-next`, `metrics-pipeline`, and
`orderbook-svc` were generated tournament/fixture modules. They were removed
from `.idea` because they obscured the actual portfolio. Their underlying
fixture directories were not deleted.

The Python GPU module intentionally uses the disjoint `benchmarks`,
`box_optimization`, `crunch_toolbox_v1`, `dualcompute`, `portable_core`,
`tools\auto_accel`, and `docs` roots. Attaching all of `E:\python_gpu` would
overlap the JE Horizon and Local Intelligence modules and cause PyCharm to
exclude one of the projects.

A bounded current probe used Python 3.10.11 and Torch 2.11.0+cu128. CPU and
NVIDIA GeForce RTX 5070 Ti execution both returned `4999950000.0` for the same
tensor sum, with `cuda_available=true`. This proves a live CPU/GPU path, not
the performance or correctness of every Python GPU workload.

## Consolidated roadmap and Rolex documents

The cross-project control tree is `.JE_horizon-roadmap`. Its
`DOCUMENT_MANIFEST.csv` traces 142 current or historically classified roadmap
and specification copies back to their source path and SHA-256. The website
has no standalone roadmap/specification sheet, recorded as `NOT_PRESENT`;
`hf-org-README.md` is included as its maintained overview.

Current trading/Rolex roadmap, specification, data-plan, and factory-plan
documents are now under
`E:\vfai-x_3.5_9b\docs\rolex\ROLEX_COMPREHENSIVE`. Fifty-two old standalone
document paths are compatibility pointers. Code, gates, source snapshots,
inputs, run directories, evidence, and archives remain at
`E:\ROLEX_COMPREHENSIVE` and are not imported into the roadmap tree.

## Local Intelligence authority finding

The live folder was inspected rather than assumed current. Within the bounded
source/document comparison covering `farm`, `li`, `server`, `integrations`,
`desktop/src`, `desktop/tests`, `tests`, `scripts`, and `docs`:

- the September 7 worktree has 189 files not present in live LI;
- 439 common paths have different content and the September 7 copy has the
  newer modification time;
- seven common paths are byte-identical;
- live LI has no unique file inside that comparison bound.

The live tree is nevertheless newer for one deployed slice: these six files
match the September 6 catalog 1–14 implementation rather than the September 7
worktree byte-for-byte:

- `farm/config.py`
- `farm/recipes/crew.py`
- `li/operator_catalog.py`
- `li/operator_service.py`
- `li/textual_app.py`
- `server/gateway.py`

The September 7 documents and focused tests report that this catalog work was
surgically ported into the proper HZ-015 tree while preserving later recovery
code. Therefore no whole-file or whole-tree copy from live LI is safe. The
September 7 worktree remains the implementation authority; live LI remains
visible in PyCharm so deployed differences can be reviewed and reconciled
deliberately.

## Portfolio control documents

- [Start here](portfolio/README.md)
- [Master project roadmap and total ETA](portfolio/MASTER_PROJECT_ROADMAP_20260907.md)
- [ISO/IEC 27001, SOC 1, HIPAA and GDPR readiness](portfolio/COMPLIANCE_AUTOMATION_ROADMAP.md)
- [Current execution handoff](portfolio/NEXT_SESSION.md)
- [Catalog/model handoff](portfolio/HANDOFF_20260907_CATALOG_MODELS.md)
- [Acceptance and decisions](portfolio/ACCEPTANCE_AND_DECISIONS.md)
- [Detailed task ledger](portfolio/TASKS_AND_CHECKLISTS.md)
- [Herizon OS AI-native research decision](portfolio/HERIZON_AI_OS_RESEARCH_20260907.md)
- [Herizon Intent Shell and governed-head architecture](portfolio/ARCHITECTURE.md#herizon-intent-shell)
- ~~Herizon Linux implemented-foundation audit~~ → archived: `docs/archive/OLD_DOCS_2026-09-24.zip` (and kept in `docs/verification/` as historical evidence)
- ~~Herizon Linux latest-source port receipt~~ → archived: `docs/archive/OLD_DOCS_2026-09-24.zip` (and kept in `docs/verification/` as historical evidence)
- ~~PyCharm tree verification (2026-09-07)~~ → superseded by `docs/verification/2026-09-24-hz004-source-map-and-file-ownership.md`
- ~~Roadmap consolidation verification (2026-09-07)~~ → archived: `docs/archive/OLD_DOCS_2026-09-24.zip` (and kept in `docs/verification/`)

> **Archive note (2026-09-24, corrected):** pre-2026-09-24 dated records + planning docs in
> `docs/superpowers/` are archived in `docs/archive/OLD_DOCS_2026-09-24.zip` (28 files +
> `MANIFEST.txt`, byte-verified) **and remain in place in the tree** (not deleted — archive is a
> copy). Two load-bearing files that the live test suite reads at runtime/collection were kept
> out of the archive: `docs/verification/2026-09-07-herizon-hz001-004-baseline.md`
> (`tests/hz/test_baseline.py:258`) and
> `docs/superpowers/plans/2026-09-13-workstore-schema-inventory.json`
> (`tests/test_work_archive.py:33`). Three docs named by the handoff briefs stay as the briefs
> require: `2026-09-07-herizon-hz015-progress.md`, `2026-09-07-herizon-hz015-file-transactions.md`,
> `2026-09-07-herizon-hz016-windows-utilities.md`. Incident: an initial archive pass deleted
> originals then a rebuild truncated the zip; 8 files (listed in the zip's `MANIFEST.txt`) are
> unrecoverable — they were untracked, unmirrored, and since re-documented in the 2026-09-24
> records. Current standing lives in the 2026-09-24 records below and in
> `handoffs/LINUX_DISTRO_AUDIT_NEXT_STEPS_20260924.md`.

## Current standing — 2026-09-24 (read these first)

| Doc | Path | Role |
|---|---|---|
| **Linux distro audit + next steps** | `handoffs\LINUX_DISTRO_AUDIT_NEXT_STEPS_20260924.md` | The single handoff passed on: verification table, tree map, gate status, next steps |
| Qwen lane gate records | `docs\verification\2026-09-24-qwen-lane-gate-records.md` | G0–G10 verdicts (one of seven met: G9) with blocking inputs |
| Qwen lane evidence ledger | `docs\verification\2026-09-24-qwen-lane-evidence-ledger.md` | Per-task verdicts and evidence paths (36 rows) |
| 11 dated verification records | `docs\verification\2026-09-24-{G0-foundation-record,hz001-baseline-reconciliation,hz002-isolation-and-rollback,hz003-lane-admission,hz004-source-map-and-file-ownership,hz044-base-comparison,hz049-vm-boot-lab,hz052-hardware-qualification,hz073-resource-measurement}.md` | Block 0 + Linux/PC OS evidence |
| Lane briefs | `handoffs\qwencomplete.md`, `handoffs\deeskseekcomplete.md` | Qwen (Linux) lane scope vs DeepSeek (cancelled) lane |
| Old docs archive | `docs\archive\OLD_DOCS_2026-09-24.zip` | 28 pre-2026-09-24 docs (byte-verified) + `MANIFEST.txt`; originals kept in tree |

- Consolidated master roadmap: `E:\python_gpu\jarvis_staging\20260907\herizon-hz001-014-source\.JE_horizon-roadmap\MASTER_ROADMAP.md`

## Organization rules

1. Cross-project status, priorities, estimates, and framework mappings live
   under `docs/portfolio`.
2. Acceptance receipts live under `docs/verification` and name exact source or
   build identities.
3. Product build/test/deployment documents remain in their product repository
   when scripts or release tooling consume them.
4. Models, credentials, installed databases, caches, generated workspaces, and
   build output stay outside this documentation tree.
5. A module attachment is navigation, not proof that a product is complete,
   deployed, tested, or safe to overwrite.
6. Compliance scope and evidence status live in `.JE_horizon-roadmap\compliance`.
   The roadmap is internal and makes no certification, attestation or legal-
   compliance claim.

## Open in PyCharm

Open this directory, not its `li` child:

`E:\python_gpu\jarvis_staging\20260907\herizon-hz001-014-source`

The window title should identify `JE_horizon`, and the Project view should show
the umbrella module plus the seven attached product/platform modules listed above.
