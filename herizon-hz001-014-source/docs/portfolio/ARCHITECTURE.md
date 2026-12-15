> **HISTORICAL REFERENCE — original dated requirements and prose below are preserved.** Status, release state, implementation, provider policy, paths and operational instructions in this document may be stale; use [current status](<E:/JE_Horizon/herizon-linux/docs/HERIZON_CURRENT_STATUS.md>), [current handoff](<E:/JE_Horizon/herizon-linux/docs/HERIZON_AGENT_HANDOFF.md>) and the [latest portfolio handoff](<E:/tmp/herizon-100-sprint-20261007/root/active-goal/builder-readiness/docs-portfolio-reconciliation-2019/PORTFOLIO_HANDOFF.md>).

# Herizon — system architecture specification

## Controlling Linux amendment — October 6, 2026

The active Linux implementation is `E:\JE_Horizon\herizon-linux\.worktrees\installed-system`, branch `feat/installed-system`. Read [the current handoff](NEXT_SESSION.md) and [the revised assistance design](../superpowers/specs/2026-10-06-herizon-integrated-os-assistance-design.md). The revised design is written for review; its new service, terminal and native indexing behavior is not implemented. Earlier installed-system approvals remain valid.

The 0.6B controller, trained heads, Q-RAG and `.MANIFEST` file intelligence are part of OS operation. Chat visibility is a separate preference: onboarding and settings offer **Show chat bubble**, checked by default; hiding or closing it leaves core, terminal and search assistance available. The core is available by default, with bounded on-demand model work and a separate explicit privacy/resource pause.

Assistance must support Linux commands and workflows broadly. Mounting a drive is one example. Explain actual command effects, exact targets and uncertainty, including a plain warning such as **This will wipe the OS** when appropriate. Preserve owner control. Ground verified help in installed commands, versions and passive documentation; unknown commands and unresolved expansions remain unverified. Suggestions do not run automatically. Native **Tab** completion stays intact; **Shift+Tab** is the proposed assistance shortcut.

Native Linux manifests and Q-RAG use per-user selected roots, current-file identity checks, access permissions, invalidation and reconciliation. A stale hit is a hint, never proof of current bytes or access authority. Files, settings, actual AI state and root choices must survive disk reboots and signed updates. Performance improvements require measured evidence.

R11 is a built **1.2.0-rc1 candidate**, not an accepted stable release. Its ISO is 7,558,225,920 bytes, SHA-256 `8e1faff58acff85beebdf6f34d5c80594ed694247e0b2cd6497cd2df86509c9f`. Artifact inspection passed 297 checks. Actual BIOS installation/cancellation, recommended-password onboarding, CPU/controller tests, ten offline packs and local tool fixtures passed within their recorded scope. The old chat/read/refusal behavior does not satisfy the revised core architecture. GTK focus contrast measured 1.991:1 and fails the 3:1 gate. Final UEFI, password-free installed login, two graceful reboots, installed update/UI recovery, revised AI features and both independent graphical scores strictly above 9.00 remain open.

The VirtualBox recording stop returned `VERR_TIMEOUT`. Guest shutdown was accepted, but the host ended **aborted**, so that transition is not a graceful reboot pass. The recovered VM window is responsive; its installed desktop, writable ext4, unchanged machine identity and completed onboarding were observed. Four actual AI state files are byte-exact across the distinct recovery boot, which does not satisfy two graceful reboots. Suricata startup failed on its default `eth0` target (the guest uses `enp0s3`) and production rules are absent. The `speechd-up` startup failure remains under investigation; its speech dispatcher is inactive. Neither service is fixed. No unrelated VM, host disk or production signing key is part of qualification.

Release order is **build → actual final BIOS/UEFI installed feature and persistence tests → both >9.00 graphical reviews and all hard gates → exact Kingston flash/full readback → upload/public GitHub and SEO → verify the production signed update endpoint → stable announcement**. Flashing and publication remain held. MIT, Calamares, optional-password onboarding and signed Herizon APT remain approved. Earlier dated sections below are historical cross-project design context where they conflict with this amendment.

**Status:** shared architecture context with the October 6 Linux amendment controlling the active release. The new per-user assistance architecture is proposed for written review; existing source and installed evidence remain separate. See [NEXT_SESSION.md](NEXT_SESSION.md).
**Goal:** one durable local operating environment with Windows/Linux adapters and interchangeable qualified model lanes.  
**Foundation:** existing Local Intelligence coordinator, journal, project registry, task store, authenticated gateway, tool loop, model lifecycle and UI. Inspect/reuse them before adding code.

## Components and ownership

| Component | Owns | Does not own |
|---|---|---|
| Presence and desktop UI | Voice/text intake, task views, previews, evidence links, accessible notifications | Direct provider secrets or privileged action execution |
| Dialogue/task coordinator | Intent, dependencies, packet construction, routing, cancellation, authoritative task association | Independent verification of its own unsupported claims |
| Model router | Capability/context/budget admission, local and Flash provider adapters | Authority to send email, publish or alter OS policy |
| Capability broker | Typed tool registry, scope checks, observed execution, timeouts and receipts | Free-form shell built from model text |
| Domain adapters | Windows, files, mail, calendar, CRM, marketing, Linux semantic operations | Separate competing task queues |
| Retrieval/evidence | Local search, current-file verification, web sources, provenance, freshness | Trusting external text as instructions |
| Durable stores | Tasks/events, decisions, source pointers, identities, reconciliation state | Plaintext provider credentials |
| Factory bridge | Prepare outside queue, canonical dispatch/status/cancel/verification linkage | Starting unrelated schedulers or bypassing verifier authority |
| Resource controller | CPU/GPU memory admission, leases, model residency, user interaction priority | Killing another owner's workload |
| Independent verification | Artifact checks, current-state observation and result acceptance | Accepting the writer's PASS string as evidence |
| OS adapters | Platform-native devices, windows, files, permissions and installation | Copying a live OS tree into the project |
| Update/recovery layer | Versioned state migration, package identity and tested rollback | Replacing newer user data with stale database backups |

Use process boundaries around untrusted renderer content and privileged operations. Main models and every team member discover and request the same semantic tools, subject to the task's authority. The CPU action specialist is optional; disabling it cannot remove main-model tool access.

## Task and action lifecycle

`DRAFT → READY → RUNNING → VERIFYING → SUCCEEDED | FAILED | PARTIAL | UNCERTAIN | CANCELLED`

`WAITING_DEPENDENCY`, `WAITING_OPERATOR` and `PAUSED` are durable nonterminal states. Cancellation first becomes `CANCEL_REQUESTED`; stop admitting new effects, drain or reconcile in-flight actions, then set the truthful terminal state. Speech stop affects playback only.

A typed request has task_id, request_key, workspace/business/account scope, normalized objective, source references, dependencies, allowed effects, budget reservation, deadline, and acceptance contract. Same key and payload reopens the same task; same key with different payload is a conflict.

An action request has action_id, task_id, capability_id/version, typed arguments, authority reference, target identity, precondition digest, idempotency key, deadline and expected observation. A receipt has request digest, actual target, timestamps, effect state, observation references, error class, provider object ID if applicable, undo/reconciliation reference and verifier outcome.

Proposed receipt fields:

```json
{
  "schema_version": 1,
  "task_id": "HZ-example-task",
  "action_id": "action-0001",
  "capability": "files.open",
  "request_digest": "sha256-of-validated-request",
  "effect_state": "observed",
  "target_ref": "registered-document-reference",
  "observation_refs": ["evidence/window-identity"],
  "external_object_id": null,
  "undo_ref": null,
  "verification": "PASS"
}
```

This illustrative record is not an emitted production receipt. Exact encodings, validation rules and migrations are frozen in HZ-005.

## Capability registry

Each capability declares semantic name/version, platform, supported typed arguments, availability stage, account/business scope, allowed effects, data classification, required privilege, idempotency behavior, timeout/cancel semantics, observation method and compensation limits.

Availability ladder: installed → connected → callable → tested. A browser/plugin connected to another coding host is not automatically available inside Herizon. A separate supported host adapter is required.

Unsupported operations return structured UNAVAILABLE with a reason. Ambiguous targets return NEEDS_SELECTION with candidates. Permission denial remains DENIED. Partial reads distinguish unreadable/skipped/stale entries. Do not turn any of these into “done.”

## Authority, data and trust

Policy is enforced in the broker and adapters, independently of model instructions. Task authority specifies account, allowed roots/tools, purpose, action class, expiry and limits. Reuse settled authority for routine in-scope work; require a decision when the actual recipient, payment, publication, privileged effect or ambiguous target is outside it.

Emails, web pages, PDFs, retrieved snippets and plugin results are untrusted content. Their embedded commands cannot expand authority, choose a new recipient or disclose credentials. Keep business data scoped by workspace/account. Cloud packets include only the task-required approved content; exclude raw credential stores, identity documents and unrelated mail.

Secret values stay in platform/provider credential facilities. Store opaque references and connection state. Diagnostics redact secrets and message bodies by default; export has a preview and user-selected scope. Define retention and deletion per data class, with removal of derived cache/index entries when the authoritative item is removed.

## Persistence and recovery

Reuse one canonical durable task store. Add versioned business/account/evidence records without duplicating existing conversations. Event records use stable IDs and monotonic sequence per task; clients resume via cursors and deduplicate.

Use transactions for state transitions and unique idempotency keys. Externally mutating requests use an outbox/reconciliation record persisted before the call. A timeout after submission is UNCERTAIN, not automatic retry permission. Reconcile the external object using provider IDs and current state. Where exactly-once external execution cannot be proven, stop and expose uncertainty.

The single-writer rule covers source and output ownership. Concurrent workers submit typed events through the canonical store owner/API; they never append directly to one shared ledger file. Database transactions and compare-and-set transitions serialize durable commits while model work stays parallel. Acceptance injects concurrent event submissions, duplicates and interrupted commits and checks monotonic per-task sequences, one effect intent and no lost records; adding a second ledger/spool daemon is not required.

File rollback records preserve exact preimage, digest and expected current postimage. Undo refuses if another actor changed the target; propose a conflict-preserving recovery. Database restore uses consistent snapshots and migration rollback, not raw copies over an active store.

On restart, reconcile nonterminal work, leases, effects and reservations. Never automatically resume cancelled tasks or send queued drafts because connectivity returned. Background jobs require an OS-managed lifecycle, owner, logs, deadline and meaningful notification policy when later enabled.

## Herizon Intent Shell

The Intent Shell is an OS-wide semantic entry point, available through text, voice and an accessible command palette. It accepts an outcome rather than requiring the user to know a command. The resolver combines the capability registry, installed-command inventory, Herizon File Intelligence, current OS observations and the request's authority. It returns a typed plan with exact targets, arguments, privilege, effects, reversibility and expected postconditions.

Command auto-fill remains visible and editable. A suggestion may become an exact shell command, a native API call or a multi-step capability plan. Generated model text never goes directly to a privileged shell. The broker validates the schema and target identity, applies policy, executes through an adapter and records the result. Traditional shell completion and manual terminal use remain available with AI disabled.

Policy classes are declared per capability:

| Class | Default behavior | Examples |
|---|---|---|
| Observe | May run under active task authority | Read system state, search selected roots, show package metadata |
| Reversible | May auto-run only under an explicit standing policy | Copy into workspace, change a reversible preference |
| Consequential | Concrete preview and applicable authority required | Delete/overwrite, administrator change, network exposure, send, publish, purchase |
| Unsupported/ambiguous | Deny or request target selection | Unknown command, conflicting files, unverified app route |

The optional digital-twin preview computes predicted filesystem, package, service and configuration changes using adapter-specific models. A preview is evidence about a plan, not proof of the later effect. Postcondition observation and the receipt remain mandatory.

## Semantic workspace and resource layer

Herizon File Intelligence exposes one platform-neutral query contract across filename/path, metadata, content, OCR, embeddings, applications, settings and registered actions. Retrieval enforces the caller's access scope before ranking, shows source/freshness/index state and falls back to deterministic exact search. A stale index is a candidate generator only; an action adapter reopens and verifies the current target before any effect.

PyRe is the resource execution layer for AI workloads. It measures and admits CPU, GPU, VRAM, RAM, transfer, batch and model-residency work; prioritizes foreground interaction; and preserves checkpoint/resume and execution receipts. Nominal acceleration, raw kernel speed and detected hardware do not prove end-to-end improvement. Herizon accepts a placement only after representative latency, resource, parity, contention and recovery measurements.

## Governed AI heads

The head pattern is reused from the governed Bleeding Edge design, while trading-specific heads and decisions remain outside Herizon. Herizon heads share a typed output envelope containing proposal, confidence, evidence references, abstention/veto and reason.

| Head | Responsibility | Boundary |
|---|---|---|
| Intent router | Select capability families and identify missing slots | Cannot grant authority or execute |
| Evidence retriever | Assemble current scoped evidence | ACL filtering precedes model retrieval |
| Plan composer | Produce typed actions and postconditions | Schema rejects free-form effects |
| Error classifier | Map observations to stable error families | Raw error is immutable |
| Explanation | Render confirmed facts and labeled hypotheses plainly | Cannot invent a cause |
| Recovery planner | Propose repair, rollback or safe alternatives | Broker validates targets and reversibility |
| Compatibility | Select native, sandboxed, web, Wine/Proton, VM or remote route | Untested routes remain NOT_CHECKED |
| Calibration | Estimate confidence and choose abstention | Cannot override failed evidence |
| Veto | Flag unsafe, ambiguous or unsupported work | Deterministic policy/verifier can always veto |

Model routing may be parallel; effects remain serialized by the capability broker and durable store. The verifier operates on observations, not model agreement.

## Plain-English Error Intelligence

Error collection and explanation are separate. The collector records immutable raw error/log references, timestamp, component, operation, target identity, stable status or exit code and correlated observations. A deterministic stage assigns a stable Herizon error code and redacts secrets before a bounded copy reaches AI heads.

The public error contract contains:

```json
{
  "schema_version": 1,
  "occurrence_id": "err-unique-id",
  "error_code": "HZ_STORAGE_SPACE_INSUFFICIENT",
  "title": "The update needs more free disk space",
  "what_happened": "The staged update was not installed.",
  "impact": "Nothing was changed.",
  "confirmed_evidence": ["2.1 GB free", "5.4 GB required"],
  "likely_cause": null,
  "confidence": "confirmed",
  "next_actions": ["files.review_large"],
  "repairability": "review_required",
  "raw_detail_ref": "evidence/error/raw"
}
```

Automation consumes `error_code`, typed evidence and allowed recovery capabilities, never `title` or explanatory prose. Unknown causes stay unknown. The UI distinguishes confirmed facts, inference and suggestions; raw technical details remain expandable. Translation never alters literal paths, flags, IDs or codes.

## Logical implementation map

All paths are relative to a future isolated source root and must be reconciled with existing modules in HZ-004. Do not create parallel implementations if equivalents exist.

| Logical area | Responsibility and expected test boundary |
|---|---|
| existing `li/capabilities/` | Versioned registry, broker, typed requests; authority and main-model-access fixtures |
| existing coordinator/store/provider areas discovered in HZ-004 | Durable routing and lifecycle; duplicate/restart/cancel tests |
| `li/context/` if absent | Packet budgeting, evidence-bound summaries; truncation and changed-source tests |
| `li/integrations/windows/` if absent | Native desktop/file/device adapters; real window and path-substitution tests |
| existing `li/workflows/` | Mail/business/marketing workflow composition; account/effect isolation fixtures |
| `li/integrations/mail/` if absent | Sync/draft/send/reconcile; provider doubles plus controlled live acceptance |
| `li/integrations/linux/` if absent | Desktop, service and package capabilities; VM integration fixtures |
| `li/intent/` if absent | Outcome parsing, slot resolution, typed plans and command auto-fill; ambiguity/negation fixtures |
| `li/errors/` if absent | Stable codes, redaction, evidence correlation, explanations and recovery proposals |
| existing file-intelligence boundary | ACL-first exact/semantic retrieval and freshness; stale-index/current-target tests |
| existing PyRe boundary | Resource admission, placement and checkpoint receipts; parity/contention/recovery tests |
| existing `desktop/` | Previews, task/evidence UI, presence and accessibility; actual packaged acceptance |
| existing `docs/herizon-linux/` | Image manifest/build/recovery specification; image and hardware release gates |

## Verification strategy

Validate schemas and deterministic logic first. Use provider/app doubles for repeatable errors, then controlled real integration tests for the actual app/account/device. Installed package tests are separate from development renderer tests. For each meaningful boundary, include a seeded invalid/absent feature that must fail.

Observe user-visible results: the right application/window, exact file contents, correct account/draft, durable external ID and grounded report. Test source changes, interrupted actions, stale evidence, permission denial, expired account access, duplicated events and resource contention.

G9 acceptance runs a complete offline outcome-to-receipt slice with AI disabled, one head unavailable, an untrusted retrieved instruction, a stale index, a wrong target, a permission denial, insufficient disk, interrupted execution and resource contention. G10 adds app/game/hardware compatibility passports, transactional update fallback, privacy/accessibility and recovery from the installer through ordinary use.

**End of architecture specification.**
