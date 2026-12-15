# JARVIS MVP operator guide

Status: **LOCAL CORE ACCEPTED / OVERALL PRACTICAL MVP PARTIAL / HERIZON HZ-015 IN PROGRESS**. The September 6 Local Intelligence source and package retain their earlier file-level rollback evidence. The September 7 isolated branch now has recoverable edit/copy/move/rename, undo and recovery under active verification. It has received authenticated Qwen 3.7 Plus and Gemini 3.8 Flash High/AGY review, but that review does not replace current-source tests. A canonical Factory task remains open; Factory remains `BLOCKED_SAFE`, and no Factory worker, scheduler or provider lifecycle was started.

**September 7, 2026 — Herizon HUD:** Isolated Electron (`Start-Herizon.ps1`) adds voice, team avatars, and Desktop PDF-open. That is **not** Windows management, not email, not a business OS. See `C:\Users\user\Desktop\JARVIS.md` Revision 41 and `docs/HERIZON_PRESENCE_STATUS.md`. The installed `Local Intelligence.exe` package does **not** yet include this HUD.

**September 7, 2026 — HZ-015 development:** the separate worktree at `E:\python_gpu\jarvis_staging\20260907\herizon-hz001-014-source` implements scoped file transactions and recovery. It is not deployed. Recovery P1 fixes have an owner-reported focused pass; independent audit, material/two-root coverage and installed-package acceptance keep the feature unavailable for operator use. See `docs/verification/2026-09-07-herizon-hz015-progress.md`.

### Herizon companion (isolated, not packaged)

- Launch: `C:\Users\user\Desktop\Start-Herizon.ps1` (isolated `desktop/`, live gateway on `:8077`).
- Mini follows the **loaded recipe**: two-model coding team → two busts; three-model testing team → three.
- Voice: Mic on, pause ~2s to send; transcript appears in the Type box. Stop talking kills Piper.
- Files: Desktop find/read only. PDFs try Acrobat.exe. This is not Explorer and not an OS file manager.
- The development worktree has edit/copy/move/rename previews and undo, but `Start-Herizon.ps1` and the installed package must still be treated as read/open-only until HZ-015 acceptance and deployment are complete.
- Do not ask Herizon to manage windows, Settings, services, mail, or the company. Those tools are not connected.

## Before beginning

- Use a registered project. An authorized task sends its `project_id`; the server resolves the canonical project root. Do not supply an execution root, workspace, or drive path to an authorized task.
- Confirm the selected project is the intended one before starting. The Desktop selector exposes registered project names; the raw project ID and root do not belong in the main task card.
- The documented local default is Qwen 3.8 at 16,384 tokens on `farm/current:qwen38-q2-16k`. Task 3 exercised that saved selection in isolation. At the September 6 preflight, the controller re-observed the exact Qwen 3.8 Q2_K tag resident in Ollama with **11,439,041,411 bytes of VRAM** and **16,384 context**. Recheck the status surface immediately before deployment because residency can change.
- Normal chat remains separate from execution. Do not treat a chat answer as checked project work.

## Choose the work mode

### Read-only scan

Use **Read-only scan** for an inventory or a bounded review of an explicitly selected folder or drive. It can report files found, read, skipped, and unreadable. A skipped or unreadable file is not reviewed. Scan roots are explicit legacy scan scope; they are not authorization for an `authorized_task`.

### Authorized project task

Use **Authorized project task** only when a registered project and a deliberate edit/test request are appropriate.

The Desktop creates a main-process-validated request with these fields:

| Field | Operator input / rule |
|---|---|
| Objective | Plain-language requested project work. |
| Project | One selected registered project; only its ID crosses the Desktop boundary. |
| Template | `python_edit_and_test`; the main process, not the renderer, fixes `discover`, `read`, `write`, and `test` capabilities. |
| Expected artifacts | One through eight exact project-relative paths, one per line or comma-delimited. Do not use absolute, drive, UNC, traversal, dot, control-character, reserved Windows-device, ADS-colon, or surrounding-whitespace forms. |
| Pytest target | One exact project-relative pytest file, optionally followed by a valid `::node_id`. |
| Request key | Generated and retained for the same-mount retry; a double click must not create a second durable task. |

The main process normalizes accepted separators and deduplicates equivalent artifact declarations. It rejects unsupported fields such as client capabilities, check objects, roots, workspaces, and execution roots. If validation refuses a declaration, correct the declaration rather than trying to bypass the project binding.

## Read the route and access state

The task card uses friendly route names and fixed explanations. It does not show raw provider tags, roots, logs, credentials, or unbounded durable messages.

| Route / access | Meaning | Operator action |
|---|---|---|
| Local Intelligence / Local execution | A local capability snapshot accepted the task. | Monitor durable phases and independent evidence. |
| Qwen / Operator action required | Qwen Personal Token Plan is interactive-only. Backend, headless, batch, Factory-worker, paid fallback, and auth-cache use are prohibited. | Use a supported interactive Qwen client only after any required sign-in; import/reconcile only the declared project evidence. |
| Gemini / Operator action required | Gemini personal OAuth is operator-mediated; no API-key, Vertex, or pay-as-you-go fallback is authorized. | Complete work only in a supported interactive Gemini client, then return to the durable task record. |

After the interactive client finishes, import only the declared artifacts against the prepared handoff digest (`POST /v1/goals/{id}/import`). Import is always `PARTIAL` until TaskVerifier reopens the files and declared tests. A wrong digest does not complete the task. Terminal `/goal --edit … --artifact FILE --test TEST` is the write/test form; plain `/goal` remains read-only discover/read.
| Local unavailable | The recorded capability snapshot cannot run the local route. | Do not claim execution. Resolve the local capability state or use the visible operator-mediated route when appropriate. |
| Factory unavailable / unsupported | Factory is currently **BLOCKED_SAFE**. | Use the local route or stop. Do not attempt a Factory workaround. |

## Progress, pause, cancel, and reopen

The durable phases are `queued`, `preparing`, `routed`, `executing`, `operator_required`, `verifying`, `paused`, `cancel_requested`, `completed`, `partial`, `failed`, and `cancelled`.

- Pause and Cancel are available during active local phases. A paused task can Resume or Cancel.
- An `operator_required` task offers Cancel, not Pause.
- `cancel_requested` means **draining cancellation**, not completion. Do not start another task merely because an old card stopped producing visible work.
- Reopen/poll the same task by its durable record. The timeline is ordered from persisted events; unavailable or stale timeline reads are labeled honestly.
- Identical request-key replay returns the original task. A different request with the same key is a conflict, not a second run.

## Evidence and result truth

Only independent verification controls a completed local task. The collapsed Evidence details may show a verified artifact digest/status and allowlisted pytest outcome. It must not be used to expose raw paths, logs, credentials, or check output.

Result wording follows the durable phase:

- **Completed**: every declared artifact verifies and every declared check is `PASS`.
- **Partial**: some durable evidence exists but verification did not certify completion.
- **Failed**: verification did not pass with no qualifying partial result.
- **Cancelled / cancel requested**: partial evidence can remain; cancellation is not a successful completion.
- **NOT_CHECKED**, `INCOMPLETE`, and `TIMEOUT` remain visible rather than being promoted to PASS.

## Factory boundary and fallback

Factory direct dispatch is **BLOCKED_SAFE / incomplete**, not a working fallback. Canonical envelope v1 currently uses shell-executed string acceptance commands and lacks an immutable, worker-independent acceptance binding for arbitrary project pytest paths. The Local Intelligence adapter must refuse before draft/dispatch; no scheduler, queue, provider, model, or live Factory action is authorized by this guide.

The prerequisite is a separately reviewed Factory contract that supplies an argv acceptance form, immutable pinned check evidence, correlated receipt/verdict evidence, and cross-process single-flight/reconciliation. Until then, choose an eligible local route or leave the task unresolved.

## Q-RAG and live-file truth

Q-RAG assistance is not proof that a file was reviewed. For each result used in a task:

1. Reopen the candidate from the current selected scope.
2. Confirm it is still within the selected root and is readable; record the current path and SHA-256 where the workflow provides it.
3. Treat missing, changed, denied, linked/escaping, unreadable, skipped, or timeout/no-match results as **NOT_CHECKED** or skipped—not as absence or completed coverage.
4. Keep sensitive/raw content out of the main UI and report the skipped reason honestly.

## Deployment and rollback checklist

The September 6 deployment completed this checklist with the manifest at `E:\python_gpu\jarvis_staging\20260906\deployment-backup-20260906T0805ET\manifest.json`. The route-resolution and packaged-E2E addenda record the reviewed live correction at commit `abfd04f`, installed archive identities, isolation gate, actual packaged Goals workflow, three viewport screenshots, and unchanged live databases/settings.

1. Confirm no overlapping writer, that the production gateway is idle, and that the intended source revision is reviewed.
2. Create a file-level backup only for files that will be overwritten. Record each original and replacement SHA-256. Do not copy or overwrite databases, settings, credentials, model trees, or live Factory state.
3. Build/package the Desktop from the reviewed revision; record package and installed-ASAR hashes.
4. Install through the approved process, then run the isolated acceptance workflow and collect screenshots plus JSON/text receipts.
5. Verify rendered installed Desktop behavior, authenticated gateway ownership, project selection, durable reopen, cancellation draining, and route/evidence displays. If any is missing, mark it `NOT_CHECKED` or `PARTIAL` and stop the rollout claim.
6. Roll back by restoring only the backed-up overwritten files, verify their hashes, restore the known gateway ownership, and recheck that no state database or settings file changed.

See the current 2026-09-24 lane records (`docs\verification\2026-09-24-qwen-lane-gate-records.md`) for the current evidence boundary; the pre-2026-09-24 acceptance preflight (`2026-09-06-jarvis-mvp-acceptance.md`) was archived to `docs\archive\OLD_DOCS_2026-09-24.zip`.
