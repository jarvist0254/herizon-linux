> **HISTORICAL REFERENCE — original dated requirements and prose below are preserved.** Status, release state, implementation, provider policy, paths and operational instructions in this document may be stale; use [current status](<E:/JE_Horizon/herizon-linux/docs/HERIZON_CURRENT_STATUS.md>), [current handoff](<E:/JE_Horizon/herizon-linux/docs/HERIZON_AGENT_HANDOFF.md>) and the [latest portfolio handoff](<E:/tmp/herizon-100-sprint-20261007/root/active-goal/builder-readiness/docs-portfolio-reconciliation-2019/PORTFOLIO_HANDOFF.md>).

# Herizon — Windows and desktop specification

**Status:** HZ-015 source implementation and edit-undo evidence repair pass focused gates in the isolated worktree. Disposable installed acceptance and final launcher/runtime cutover remain open. See `NEXT_SESSION.md`.  
**Tasks:** HZ-011–020, HZ-039–043.  
**Inherited requirements:** U01–U11, U16, U22–U26. See [acceptance](ACCEPTANCE_AND_DECISIONS.md).

## Product outcome

Herizon operates the user's real applications, windows, documents, devices and selected ordinary settings. Voice and typed commands use the same task identity and capability broker. It shows the effect, failure or uncertainty and provides undo where possible. Presence graphics support this workflow; they do not substitute for it.

## Native integration design

Keep physical desktop/audio/window actions in the Windows user session. The existing WSL gateway sends authenticated typed requests to a narrow Windows adapter. A privileged verifier/service is separate from interactive desktop automation; do not assume a service can interact with the logged-in desktop.

Prefer an application's supported API/CLI/plugin interface. Use Windows UI Automation where controls are exposed, and a bounded visual adapter only when the supported interface is insufficient. Resolve the current window/control before each action. Microsoft describes UI Automation as exposing elements and functionality through providers; this supports the adapter direction but does not prove every installed application is automatable. [UI Automation providers](https://learn.microsoft.com/en-us/windows/win32/winauto/uiauto-providersoverview)

Validate the IPC peer, protocol version, operation schema, argument length, authority and task association. Renderer text cannot become unrestricted shell. Map registered app IDs to verified executable identities and typed argument arrays. Keep network/browser parameters separate from process arguments.

## Capability matrix

| Capability | Inputs and behavior | Required observation | Failure/undo |
|---|---|---|---|
| apps.inventory | Bounded registry/Start Menu/portable-root and supported plugin inventory | Versioned app identity and automation surface | Unknown surface remains not callable |
| apps.launch | Registered app ID, document reference, typed options | Matching process/window and expected document | Process launch alone is not success; no force close as rollback |
| windows.list | Current session and permitted metadata scope | Window identity, owner process, title/accessibility identity | Secure/inaccessible surfaces reported |
| windows.focus | Selected identity plus freshness | Foreground identity actually matches | Focus restriction/changed handle returns partial |
| windows.arrange | Identity, chosen display/work area, bounds | Actual bounds within work area | Restore prior bounds if identity unchanged |
| files.find/read | Registered roots, query, size/type bounds, current source check | Current path/digest and coverage status | Stale result re-resolved; unreadable is explicit |
| files.open | Selected document and app preference | Correct current document opened visibly | Ambiguity asks for selection; unsupported type stays unavailable |
| files.copy/move/rename | Exact source/target, overwrite choice and preconditions | Correct target contents/metadata and source state | Conflict-preserving inverse with digest checks |
| files.edit | Source identity, proposed patch and acceptance | Exact intended content; unrelated files unchanged | Restore preimage only if postimage still matches |
| clipboard.read/write | Explicit content scope and user action | Current clipboard value or acknowledged redacted identity | No passive clipboard scraping; restore only if unchanged |
| notifications.show | Task event, severity, quiet-hours policy | Delivery state distinct from user acknowledgment | Deduplicate; do not repeat routine successes |
| devices.audio/display | Selected physical endpoints and display identity | Real playback/capture/placement | Typed fallback and visible recovery |
| settings.inspect/change | Named supported setting, old/new values | Read-back from authoritative interface | Transactional reversal if still owned |
| system.health | Bounded current process/resource/storage observations | Timestamped facts and UNKNOWN states | No stale PID health assertions |
| maintenance.prepare | Named package/service/backup task and impact | Reviewable plan and recovery requirement | Execution is a later privileged capability |

Closing an app with unsaved work, killing a process, installing software, changing services or altering OS security is not a side effect of ordinary window focus. Add those capabilities only with explicit scope, preflight and recovery in HZ-042.

## File intelligence beyond Desktop

Resolve Windows Known Folders and user-selected project roots. Do not hardcode Desktop as the entire accessible filesystem. Store selected-root identity and exclude unapproved roots; a drive letter is not a permanent device identity.

Use Q-RAG as a locator where available, then verify current existence, canonical target and content identity. A no-match or unavailable index becomes NOT_CHECKED and a bounded filesystem fallback, not “file absent.” Inventory coverage reports total visited, read, skipped, unreadable and pending with explicit search bounds.

Enforce path containment against junctions/reparse points, links, drive-relative paths, alternate streams, UNC paths and replacement races. Use trusted native handling at sensitive boundaries; a string prefix check is inadequate. Initial mutable scope is regular files in registered roots. Cross-volume move is copy-verify-remove, with removal separately admitted after verification; partial progress is recoverable.

Opening “the latest proposal” requires a defined freshness field and approved status, not arbitrary filename sorting. If two candidates fit, show both. Store an open-with-app map per type/user choice; prefer Adobe for PDF when chosen and present, Word for supported documents when chosen, and Explorer for folders. Never claim a file opened just because a command returned zero.

For bulk changes, show the complete bounded action list, conflicts and total count before applying. Snapshot only the affected data. No broad OS/model/database tree copies.

## Apps and plugins

Inventory these as candidates from actual machine discovery, not guaranteed integrations: PyCharm, browsers, document viewers/editors, business tools, local MCP/plugins and file managers. For each record installed, connected, callable and tested separately.

PyCharm integration should open the selected project/file, navigate to an artifact and expose supported task/test results if a legitimate interface exists. Installing a plugin inside another host does not grant Herizon access to its tools. Create an adapter against the host's documented surface and test with an isolated profile.

Main local models and individual team members must each request representative app/plugin actions through the shared broker. Repeat with CPU action acceleration disabled.

## Voice and presence

Reuse reported Whisper/Piper and existing mini/presence behavior where qualified; do not replace working speech merely because an older plan proposed a different library. Qualification, dependency isolation and physical tests decide the retained stack.

- Push-to-talk and local optional wake mode, selected microphone/speaker, visible mute/capture state.
- Distinguish Stop talking from Cancel task; discard late audio by turn/utterance identity.
- Test speaker feedback, negation, proper names, room noise and unplug/reconnect.
- Show current task/result in text even when speech fails.
- Retain desired animated presence and right-side monitor placement; device identity, mixed DPI, negative coordinates and sleep/wake are explicit cases.
- Voice commands that could send, delete or change privileged state display the exact target; uncertain speech cannot silently choose it.
- Measure voice and avatar overhead while actual local models generate. Keep resource limits intact.

Proposed targets: typed action acknowledgment p95 under 500 ms; warm speech interruption p95 under 300 ms; first meaningful warm local spoken response p95 under 4 seconds for the finite simple-command set. Record cold loads separately and mark missed targets honestly. These are acceptance targets to test, not present performance claims.

## Demonstration sequence

1. Register a disposable work folder containing two proposal versions, a PDF and a text fixture; select an intended application.
2. Find the approved proposal by evidence, open and focus it, then arrange its window.
3. Rename/copy a fixture, verify bytes, undo, and verify restoration.
4. Change the fixture externally before undo; Herizon must preserve the new contents and report conflict.
5. Repeat selected actions by voice, with microphone/speaker and display observations.
6. Disconnect WAN and repeat local open/find/voice. Break the adapter and confirm no false success.
7. Repeat against the actual installed Herizon package and save package identity plus evidence.

## Package and maintenance gate

Package the integrated functionality only after source and actual desktop acceptance. Record source/package hashes, migration effects and the existing install baseline. Upgrade preserves conversations, saved projects, accounts and model selections. Rollback restores application compatibility without overwriting newer user records.

Future maintenance adds process/service actions, backup/restore, package installation and diagnostics one capability at a time. Windows recovery must still work without Herizon or internet. Do not replace Explorer, disable protections or patch signed system binaries to achieve “deep integration.”

**End of Windows specification.**
