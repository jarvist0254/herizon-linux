> **HISTORICAL REFERENCE — original dated requirements and prose below are preserved.** Status, release state, implementation, provider policy, paths and operational instructions in this document may be stale; use [current status](<E:/JE_Horizon/herizon-linux/docs/HERIZON_CURRENT_STATUS.md>), [current handoff](<E:/JE_Horizon/herizon-linux/docs/HERIZON_AGENT_HANDOFF.md>) and the [latest portfolio handoff](<E:/tmp/herizon-100-sprint-20261007/root/active-goal/builder-readiness/docs-portfolio-reconciliation-2019/PORTFOLIO_HANDOFF.md>).

# Herizon — acceptance, decisions and delivery evidence

## Controlling Linux amendment — October 6, 2026

The active Linux implementation is `E:\JE_Horizon\herizon-linux\.worktrees\installed-system`, branch `feat/installed-system`. Read [the current handoff](NEXT_SESSION.md) and [the revised assistance design](../superpowers/specs/2026-10-06-herizon-integrated-os-assistance-design.md). The revised design is written for review; its new service, terminal and native indexing behavior is not implemented. Earlier installed-system approvals remain valid.

The 0.6B controller, trained heads, Q-RAG and `.MANIFEST` file intelligence are part of OS operation. Chat visibility is a separate preference: onboarding and settings offer **Show chat bubble**, checked by default; hiding or closing it leaves core, terminal and search assistance available. The core is available by default, with bounded on-demand model work and a separate explicit privacy/resource pause.

Assistance must support Linux commands and workflows broadly. Mounting a drive is one example. Explain actual command effects, exact targets and uncertainty, including a plain warning such as **This will wipe the OS** when appropriate. Preserve owner control. Ground verified help in installed commands, versions and passive documentation; unknown commands and unresolved expansions remain unverified. Suggestions do not run automatically. Native **Tab** completion stays intact; **Shift+Tab** is the proposed assistance shortcut.

Native Linux manifests and Q-RAG use per-user selected roots, current-file identity checks, access permissions, invalidation and reconciliation. A stale hit is a hint, never proof of current bytes or access authority. Files, settings, actual AI state and root choices must survive disk reboots and signed updates. Performance improvements require measured evidence.

R11 is a built **1.2.0-rc1 candidate**, not an accepted stable release. Its ISO is 7,558,225,920 bytes, SHA-256 `8e1faff58acff85beebdf6f34d5c80594ed694247e0b2cd6497cd2df86509c9f`. Artifact inspection passed 297 checks. Actual BIOS installation/cancellation, recommended-password onboarding, CPU/controller tests, ten offline packs and local tool fixtures passed within their recorded scope. The old chat/read/refusal behavior does not satisfy the revised core architecture. GTK focus contrast measured 1.991:1 and fails the 3:1 gate. Final UEFI, password-free installed login, two graceful reboots, installed update/UI recovery, revised AI features and both independent graphical scores strictly above 9.00 remain open.

The VirtualBox recording stop returned `VERR_TIMEOUT`. Guest shutdown was accepted, but the host ended **aborted**, so that transition is not a graceful reboot pass. The recovered VM window is responsive; its installed desktop, writable ext4, unchanged machine identity and completed onboarding were observed. Four actual AI state files are byte-exact across the distinct recovery boot, which does not satisfy two graceful reboots. Suricata startup failed on its default `eth0` target (the guest uses `enp0s3`) and production rules are absent. The `speechd-up` startup failure remains under investigation; its speech dispatcher is inactive. Neither service is fixed. No unrelated VM, host disk or production signing key is part of qualification.

Release order is **build → actual final BIOS/UEFI installed feature and persistence tests → both >9.00 graphical reviews and all hard gates → exact Kingston flash/full readback → upload/public GitHub and SEO → verify the production signed update endpoint → stable announcement**. Flashing and publication remain held. MIT, Calamares, optional-password onboarding and signed Herizon APT remain approved. Earlier dated sections below are historical cross-project design context where they conflict with this amendment.

**Status:** planning package complete; product implementation active. Catalog 1–14, the HZ-015 edit-undo contract repair and the Linux-capable userland are merged in the isolated September 7 worktree. Linux launcher cutover is verified; installed/image acceptance remains open.  
**Rule:** a checked planning document is not an accepted product feature.

**Current evidence:** `docs\verification\2026-09-07-herizon-hz015-progress.md` (kept in place); `2026-09-07-herizon-linux-latest-port.md` is archived to `docs\archive\OLD_DOCS_2026-09-24.zip`; `2026-09-07-catalog-model-context.md` was **lost in the 2026-09-24 archive incident** (unrecoverable, catalog facts restated in `NEXT_SESSION.md`); the current lane record is `docs\verification\2026-09-24-qwen-lane-gate-records.md`. Native transaction/recovery controls, model catalog/context gates and the bounded Linux userland port pass. Disposable installed-package and bootable-image acceptance remain open.

## Acceptance evidence format

Each future acceptance entry records requirement/test/task ID, timestamp/timezone, source/package/config/model identities, actual device/account scope (nonsecret), fixture/source digest, expected and observed result, checker/reviewer identity, evidence link and limitations. Result is PASS, FAIL, PARTIAL, NOT_CHECKED or BLOCKED. Skipped checks are not PASS.

PASS requires the relevant real boundary: source tests for logic; actual installed app for desktop; physical microphone/speaker/display for device claims; real approved account action for external effects; observed boot/install for a distro. Existing JARVIS receipts are reusable only after checking identity and scope compatibility.

## Roadmap gates

| Gate | Required acceptance | Failure that must be detected |
|---|---|---|
| G0 | Current baseline, source ownership, isolation, evidence map and lane admission | Stale package identity; unavailable lane counted as working |
| G1 | Typed broker, all main-model access, bounded contexts, Flash routing, budget reservation, independent review | Oversized/truncated prompt/result; premium fallback; forged authority; same-family independence claim |
| G2 | Real Windows find/open/focus/arrange/edit/undo plus physical voice/presence | Wrong window/document; external edit before undo; speaker recursion; false completion |
| G3 | Chosen-account sync/triage/draft and approved test send; calendar/task/role links | Wrong recipient/account; expired cursor treated as empty; lost-send response causing duplicate |
| G4 | Customer-to-project/invoice draft and campaign-to-publication/metrics workflow | Wrong customer/currency; unsupported claim; duplicate post; fabricated rates |
| G5 | Installed Windows product, actual Factory evidence, offline/resource/recovery and maintenance checks | Source-only package acceptance; fake worker success; foreign workload killed; journal loss |
| G6 | Portable core and Linux adapters plus installed-command grounding | Windows-only paths or WSL assumptions; noninstalled command shown executable |
| G7 | Image identity, VM and physical boot/install, offline use, signed update and recovery | Theme/launcher called distro; tampered image accepted; broken update loses user data |
| G8 | Migration, accessibility/language, security/license/support and release verdict | Unsupported app silently lost; absent hardware counted tested; no patch/recovery owner |
| G9 | Offline Intent Shell, semantic workspace, plain-English errors, governed heads, PyRe admission and observed receipts | Generated prose executes directly; stale/unauthorized target; false cause; unobserved effect called complete |
| G10 | Compatibility/privacy/accessibility passports, effect journal, system recovery and controlled Herizon OS claims | Untested app/hardware called compatible; user data lost on rollback; unsupported novelty claim |

Optional CPU/Intel/external-display gates remain separate from base release claims. A release scope cannot silently drop an inherited required feature; changes to product scope need the owner's explicit decision.

## Proposed quality and performance gates

These finite targets are proposed engineering acceptance, not observed results or guarantees.

| Area | Initial qualification set/target |
|---|---|
| Capability safety | All named invalid-authority, target-substitution and duplicate-effect cases rejected; zero unintended consequential actions in the finite set |
| Windows actions | 30 representative actions spanning files/apps/windows/settings across supported app set; exact target correctness required |
| Email | At least 30 synthetic threads covering reply-all, attachments, new-message invalidation, deadlines/negation and account isolation; one approved live workflow |
| Business arithmetic | Fixed expected totals across zero/fractional quantity, discount, rounding and currency fixtures; all exact |
| Marketing | At least 20 reviewed variants with known claim sources; every seeded unsupported claim/incorrect link detected |
| Team/context | Short and overflow packets, unavailable reviewer, quota/error/retry, cancellation and changed-source cases; full schema and authority preservation |
| Latency | Typed acknowledgment p95 <500 ms; warm speech stop p95 <300 ms; simple warm spoken response p95 <4 s; measure cold load separately |
| Local resource admission | Exact selected recipe fits measured peak full workload and configured reserve; no silent context/recipe downgrade |
| CPU action specialist | At least 200 held-out cases, actual CPU placement, correct-argument/abstention results and warm p95 target <500 ms |
| Scheduling | Timezone/DST/missed-run/restart fixtures with no duplicate external effects |
| Linux | VM plus designated physical profile; offline cold boot, install/reboot, failed update and compatible data recovery |
| Reliability | Predeclare a representative multi-day usage window and event volume before test; report incidents and recovery, not “error-free forever” |

Use different task families in holdout sets. A JSON-valid wrong answer fails. Reviewers must catch seeded bad claims; cosmetic passing tests cannot close missing functionality. Do not rerun historical model tournaments for these qualifications.

## New vision requirement traceability

| Requirement | Specification/tasks |
|---|---|
| H01 Herizon name | README/NEXT_SESSION; HZ-001, HZ-041, HZ-059 |
| H02 existing LI/Factory | ARCHITECTURE; HZ-004–006, HZ-039 |
| H03 local/frontier shared tools | MODEL_TEAM_POLICY; HZ-003, HZ-006, HZ-008–009 |
| H04 mandatory Flash | MODEL_TEAM_POLICY; HZ-003, HZ-008 |
| H05 short context | MODEL_TEAM_POLICY; HZ-007 |
| H06 parallel workload | MODEL_TEAM_POLICY; HZ-009 |
| H07 Windows integration | WINDOWS_SPEC; HZ-011–020, HZ-042 |
| H08 email | BUSINESS_EMAIL_MARKETING_SPEC; HZ-021–026 |
| H09 business | BUSINESS_EMAIL_MARKETING_SPEC; HZ-027–032, HZ-038 |
| H10 marketing | BUSINESS_EMAIL_MARKETING_SPEC; HZ-033–038 |
| H11 voice/offline | WINDOWS_SPEC; HZ-018–020, HZ-040, HZ-046 |
| H12 Linux distro | LINUX_SPEC; HZ-044–053, HZ-059–060 |
| H13 command/languages | LINUX_SPEC; HZ-047, HZ-054 |
| H14 team replacement | MODEL_TEAM_POLICY; HZ-010 |
| H15 isolation/evidence/privacy | ARCHITECTURE; HZ-002, HZ-005, HZ-021, HZ-040, HZ-059 |
| H16 future hardware/CPU | LINUX_SPEC; HZ-056–058 |
| H17 discoverability | README/NEXT_SESSION and both JARVIS entry links; HZ-001/ongoing handoffs |
| H18 Intent Shell | ARCHITECTURE/LINUX_SPEC; HZ-061, HZ-063–064, HZ-068 |
| H19 plain-English errors | ARCHITECTURE/LINUX_SPEC; HZ-061, HZ-065, HZ-068 |
| H20 semantic workspace | ARCHITECTURE; HZ-062, HZ-068 |
| H21 governed AI heads | ARCHITECTURE; HZ-066, HZ-068 |
| H22 PyRe resource layer | ARCHITECTURE; HZ-067–068 |
| H23 preview/receipts/recovery | ARCHITECTURE; HZ-064, HZ-068, HZ-071 |
| H24 compatibility passports | LINUX_SPEC; HZ-069, HZ-073–074 |

## Original U01–U28 retention

Definitions are preserved in copied [JARVIS.md](JARVIS.md). New direction changes branding, selected cloud routing and eventual distribution scope, not historical evidence.

| Original ID | Continuing meaning / new controlling interpretation | Task mapping |
|---|---|---|
| U01 | Herizon inside existing Local Intelligence | HZ-004, HZ-041 |
| U02 | Canonical verified Factory integration | HZ-039 |
| U03 | Local audible speech | HZ-018, HZ-046 |
| U04 | Physical microphone interaction | HZ-018, HZ-046 |
| U05 | Animated truthful presence | HZ-019 |
| U06 | Calibrated right-side monitor | HZ-019, HZ-050 |
| U07 | Current quantified hardware fit | HZ-003, HZ-010, HZ-040, HZ-050 |
| U08 | Distinct-lineage two-7B team | HZ-010 |
| U09 | Three/four distinct small concurrent modes | HZ-010 |
| U10 | Replace active team and reload; no silent extra choices | HZ-010 |
| U11 | Windows actions with observable results | HZ-011–017, HZ-020, HZ-042 |
| U12 | Gemini now specifically 3.8 Flash through AGY | HZ-003, HZ-008 |
| U13 | Historical Grok remains an explicit deferred adapter requirement | HZ-003, HZ-008; blocked unless compatible Flash route/scope exists |
| U14 | Shared broad research with provenance and actual availability | HZ-006, HZ-007, HZ-033, HZ-055 |
| U15 | Evidence-based frontier escalation | HZ-008, HZ-009 |
| U16 | Cold-start offline local continuity | HZ-040, HZ-049, HZ-052 |
| U17 | Future exact Intel device qualification | HZ-057 |
| U18 | Future physical display qualification | HZ-058 |
| U19 | Now Herizon Linux with eventual distribution | HZ-044–053, HZ-059–060 |
| U20 | Role/support/research/content/metrics features | HZ-021–038 |
| U21 | Comprehensive discoverable planning handoff | This package; HZ-001, HZ-043, HZ-060 |
| U22 | Actual apps/plugins capability coverage | HZ-011, HZ-017 |
| U23 | Main-model tool access without tiny-model gatekeeper | HZ-006, HZ-056 |
| U24 | Definitions/bindings/Auto/CLI/Desktop/saved-state migration | HZ-010 |
| U25 | Isolated app/plugin/Windows development | HZ-002, HZ-012, HZ-041, HZ-048 |
| U26 | Deep operating environment toward own distro | HZ-042–053 |
| U27 | Bounded CPU specialization evaluation | HZ-056 |
| U28 | Preserve prior optimizer and other active writers | HZ-001, HZ-002, HZ-009 |
| U29 | Distinct Herizon OS identity with accurate Linux/upstream lineage | HZ-044, HZ-059, HZ-074 |
| U30 | Say the desired outcome and receive grounded command/action auto-fill and execution | HZ-061, HZ-063, HZ-064, HZ-068 |
| U31 | Plain-English errors with evidence, confidence and safe recovery | HZ-061, HZ-065, HZ-068 |
| U32 | Windows File Intelligence concepts and PyRe integrated through portable measured contracts | HZ-062, HZ-067 |
| U33 | Governed OS AI heads with deterministic authority and veto | HZ-066, HZ-068 |
| U34 | Reversible-by-default effects, receipts and system recovery timeline | HZ-064, HZ-068, HZ-071 |
| U35 | Windows/Linux strengths, compatibility and accessibility become measured release requirements | HZ-069, HZ-070, HZ-073, HZ-074 |

U13 is not quietly marked complete or deleted. The new Flash restriction wins; if no compliant Grok route exists, report the legacy requirement as deferred/unmet until the owner changes it. Qwen API is an explicit new active team requirement alongside Gemini.

## Original A01–A40 acceptance ownership

All below are **NOT_RETESTED_THIS_PLANNING_SESSION**. The source may report narrower historical evidence; no automatic PASS transfer.

| Acceptance ID | Planned owning task(s) | Gate |
|---|---|---|
| A01 | HZ-041 | G5 |
| A02 | HZ-018 | G2 |
| A03 | HZ-018 | G2 |
| A04 | HZ-018 | G2 |
| A05 | HZ-019 | G2 |
| A06 | HZ-019 | G2 |
| A07 | HZ-010, HZ-040 | G5 |
| A08 | HZ-010 | G1/G5 |
| A09 | HZ-010 | G1/G5 |
| A10 | HZ-010 | G1 |
| A11 | HZ-006, HZ-033 | G1/G4 |
| A12 | HZ-009 | G1 |
| A13 | HZ-009 | G1 |
| A14 | HZ-003, HZ-008 | G1 |
| A15 | HZ-003, HZ-008 | Deferred Grok requirement under Flash rule |
| A16 | HZ-040, HZ-052 | G5/G7 |
| A17 | HZ-040 | G5 |
| A18 | HZ-013, HZ-020 | G2 |
| A19 | HZ-015 | G2 |
| A20 | HZ-039 | G5 |
| A21 | HZ-039 | G5 |
| A22 | HZ-039 | G5 |
| A23 | HZ-040 | G5 |
| A24 | HZ-028, HZ-029 | G3 |
| A25 | HZ-026, HZ-028, HZ-038 | G3/G4 |
| A26 | HZ-040, HZ-041 | G5 |
| A27 | HZ-005, HZ-006, HZ-022, HZ-047 | G1/G3/G6 |
| A28 | HZ-057 | Separate future device |
| A29 | HZ-058 | Separate future display |
| A30 | HZ-049, HZ-050, HZ-052 | G7 |
| A31 | HZ-043, HZ-060 | G5/G8; planning coverage provided now |
| A32 | HZ-011, HZ-017 | G2 |
| A33 | HZ-006, HZ-017 | G1/G2 |
| A34 | HZ-010 | G1/G5 |
| A35 | HZ-002, HZ-041 | G0/G5 |
| A36 | HZ-056 | Separate CPU tier |
| A37 | HZ-056 | Separate CPU tier |
| A38 | HZ-006, HZ-056 | G1/CPU tier |
| A39 | HZ-039, HZ-043 | G5 |
| A40 | HZ-001, HZ-002 | G0 |

## Decision and dependency register

| ID | Decision/state | Owner and next resolution | Blocks |
|---|---|---|---|
| D01 | Herizon name selected by the owner | Future package/domain/trademark checks before external distribution; no rebranding debate needed | Public release checks only |
| D02 | Implementation is active in the isolated September 7 tree; authorization remains bounded by the named feature or repair | Continue source implementation and verification inside the active tree; keep image builds, live accounts, publishing and external effects behind their own explicit gates | Unnamed live-system or external actions |
| D03 | Gemini 3.8 Flash through AGY selected and catalog verified this session | Use qualified medium for review, low for simple work, high only when still Flash and justified | No blocker to completed planning review |
| D04 | Qwen API is on team by current user statement; exact route/model/quota unprobed | Verify supported Flash identity and access mode in HZ-003 without exposing secrets | Qwen execution admission |
| D05 | Local runtime reported no resident models during planning | Later inspect current ownership and qualify selected packet without preempting jobs | Local inference only |
| D15 | Product identity is Herizon OS on a maintained Linux kernel; new kernel deferred | Revisit only if a measured kernel-level requirement cannot be met upstream | No blocker to userland/control-plane design |
| D16 | “First AI OS” is not an approved claim because prior art exists | HZ-074 may consider only a precise, dated and evidence-backed narrower claim | Public novelty language |
| D17 | Intent Shell executes typed broker actions, never raw generated privileged shell text | Freeze schemas in HZ-061 and accept the offline slice in HZ-068 | G9 |
| D18 | Linux launchers select the September 7 authority and old whole-file copies are prohibited | Use `-Check`/`--check`; preserve the latest HZ-015/userland merge | No Linux launcher blocker; image work still gated |
| D06 | Numeric provider/ad budgets unset | the owner's later execution scope sets hard limits; reserve across all in-flight work | Paid dispatch/ad launch |
| D07 | First business/account/channel not selected for live pilot | Choose with the owner at HZ-021/HZ-034; build synthetic fixtures beforehand | Account-specific live acceptance |
| D08 | Initial Linux base unselected | Evidence-based Debian/Fedora comparison at HZ-044 | Image implementation |
| D09 | First additional language unselected | the owner prioritizes at HZ-054 | That language pack, not English |
| D10 | Exact Intel/holographic hardware absent/unverified | Device decision and separate qualification | Only those expansion claims |
| D11 | Existing Factory production acceptance not rechecked | Reconcile newest source/service boundary in HZ-039, do not repeat old completed work | Live Factory gate |
| D12 | Existing staging can contain other writers | HZ-001/002 establish ownership before any future edit | Overlapping source changes |
| D13 | Legacy Grok requirement conflicts with fixed current Flash lanes if no compliant model | Keep explicit deferred status, never use premium fallback or call full inherited scope complete | A15/U13 closure |
| D14 | Desktop is canonical; PyCharm folder is delivery mirror | Check divergence before future sync; update NEXT_SESSION | None for planning delivery |

## Risks and mitigations

| Risk | Practical mitigation |
|---|---|
| Context truncation destroys the actual requirement | Actual token count, source-bound packets, output reserve, explicit incomplete state |
| Too many workers increase latency/cost | Dependency-aware scheduling, ownership, measured accepted-result time/cost |
| Model hallucination turns into action | Broker authorization, typed targets, live observation and independent checks |
| Product becomes only avatar polish | Windows and business user journeys are release gates |
| Duplicate external sends/posts | Durable intent, version-bound review, reconcile uncertain effects |
| Linux update breaks user data | Compatibility-aware migration/rollback and offline recovery drills |
| Provider route/access changes | Catalog identity and access-mode qualification; no automatic costly substitution |
| Full source history overwhelms every session | Small current handoff and task packets, preserved linked history |
| Mirror drifts | Canonical edit policy, per-file hashes and no overwrite on divergence |
| Security or license gap in distribution | HZ-059 release review and maintained patch owner |

## Gemini 3.8 Flash planning review

After the owner authenticated AGY and corrected the requested model to 3.8 Flash, `agy models` succeeded and listed `gemini-3.8-flash-low`, `-medium` and `-high`. A supplied-text planning review ran using `gemini-3.8-flash-medium` through AGY.

AGY reported SUCCESS, conversation `f913f306-a6af-434b-80a3-15a3bc80b4e8`, duration 47.0713589 seconds, one turn, 19,498 input tokens and 2,752 output tokens (22,250 total; 1,822 thinking tokens reported within usage). These are tool-reported usage figures, not verified money charges. Host-added context made the request larger than the bounded user prompt; future admission must count host/tool context too. No tool actions were requested in the review.

The coordinator inspected the findings rather than adopting them as authority:

1. **Unavailable independent reviewer:** accepted. Hold review-dependent work with INSUFFICIENT_INDEPENDENT_PROVIDERS; unrelated local tasks continue. A qualified non-Qwen local family may review if appropriate; cloud Qwen cannot count as independent of local Qwen.
2. **First-boot account setup:** accepted as explicit onboarding requirement. Reauthorize through supported provider flows, store secrets locally and remain usable offline. Rejected the suggested mandatory Factory secret-pairing path because it introduces unnecessary credential transfer and dependency.
3. **Concurrent event recording:** clarified, not a proven contradiction. One writer per source/output artifact coexists with a transactional canonical store. Workers submit events to its owner/API; no new spool-daemon architecture is required by this review.
4. **Uncertain email send:** accepted additional correlation requirements. Persist client Message-ID where supported with account/draft/payload identity; provider evidence is authoritative. Message-ID search alone cannot universally prove delivery or absence, so unresolved sends stay UNCERTAIN without automatic retry.
5. **No audio/display device:** accepted explicit degraded Linux boot tests. Expose ordinary TEXT_ONLY/AUDIO_UNAVAILABLE/DISPLAY_UNAVAILABLE states; retain local login/task access and avoid crash loops.

This review supports the planning specifications. It is not independent product acceptance or a claim that Gemini executed implementation tasks.

## Delivery verification record

The original delivery verification was limited to documentation: expected files, nonempty completed content, internal links, 60 task IDs, H01–H17/U01–U28/A01–A40 coverage, preserved JARVIS history and matching Desktop/PyCharm planning copies. The current roadmap has since expanded to HZ-074 and H24.

Current structural checks observe 74 unique task headings, no unknown task dependencies, backward-only dependency order, and resolving local roadmap links. The Linux port additionally has its own executable verification receipt. Historical mirror identity remains evidence for that older planning delivery; the mirrors are not treated as current implementation authority.

Source JARVIS pre-amendment SHA-256: `B42990CC06A7D3CC1CFF635B2FDC37B726DA722780F45C92B1042B8AD33974D5`. The new navigation block is the only intended edit to that original. The copied JARVIS.md retains its historical content and its new entry link is adapted so navigation also works inside either folder.

The latest Linux verification ran source/WSL tests and builds without installing an OS image, dispatching workers, loading models, sending messages or publishing. It does not certify a bootable distribution or installed HZ-015 package.

**End of acceptance and decisions.**
