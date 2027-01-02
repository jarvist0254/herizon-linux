# Herizon Linux 1.2.4.1-rc.4 — User Manual

Herizon Linux by JE Horizon is a Debian 13 (Trixie) system with an Xfce desktop and a local assistant. This guide describes the RC4 candidate: product version `1.2.4.1-rc.4`, intended Debian package version `1.2.4.1~rc.4-1`. The new RC4 ISO is based on Debian 13.8. Installing Herizon package updates alone does not replace an existing Debian base; normal Debian updates are separate. Check what is installed on your computer; a candidate description does not prove an upgrade or hardware test succeeded.

## Open this guide

Choose **Manual** in Chat, open **Herizon Linux Manual** from the application menu, or run `herizon-manual`. In the Chat manual window, choose English or an installed language quick guide, enter a term such as “search scope” and select **Find next**. The quick guides are shorter and may not yet describe RC4 changes; this English manual is the RC4 reference. The English files are `/usr/share/herizon/manual/USER_MANUAL.md` and `/usr/share/herizon/manual/manual.html`; the HTML copy has a local text search. Documentation copies may also be installed under `/usr/share/doc/herizon/`. Run `man herizon` for terminal chat options.

## Desktop and Chat

Use the Xfce menu to open the file manager, browser, terminal or an installed application. To open a Word document, double-click it in the file manager and select a compatible installed program such as LibreOffice Writer. Use **File → Save As** to choose another name or format. Use **Create Folder** or `Ctrl+Shift+N` to make a folder. Available programs and format support depend on what is installed.

The floating **Chat** button opens and hides the assistant panel. Drag it to move it, use arrow keys while it has focus, or press **Home** to reset its position. Hiding the panel or bubble changes visibility; it does not stop assistance. If the bubble is hidden, open **Herizon Chat** from the application menu to restore it. Display changes and multiple monitors still require testing on your hardware.

## First setup and appearance

At first sign-in, setup presents the account, chat visibility, pause and data-retention choices. Review the shown values before finishing. Folder boxes lead to native search policy review; selecting a box alone does not apply owner policy. Setup keeps the existing account password by default. To change it, select **Change account password** and enter and confirm a new password. A blank, locked or expired password cannot be kept; choose a new one. If the account itself is expired or its password-aging policy is invalid, an administrator must repair it before setup; changing the password alone will not fix that. Before applying, review the confirmation: setup disables automatic desktop sign-in and locks the root account; separately configured sudo policy is independent. Use your account credentials when the system asks for authorization. Settings can be reviewed later in Chat.

To change the desktop appearance, open **Applications → Settings → Appearance** and select a theme. Chat settings also offer Dark theme and Light theme controls. To change keyboard layout, open Xfce **Settings → Keyboard → Layout**, review the layout list and select the desired layout. For a network connection, use the desktop network menu and inspect its status before opening a browser.

## Local answers and diagnostics

Chat can answer questions, explain commands, look up the installed guide, draft text and propose supported actions. It uses the installed Qwen3 0.6B model and local helpers when available. Some answers come from a built-in rule, local system probe, manual or document route instead of the model. It can misunderstand requests and return incorrect or incomplete answers. Check important information and review generated code.

Local chat can work without internet or a cloud account when its local model and service are available. This is not a system-wide network or privacy guarantee: browsers, updates, optional Voice features and other apps may use the network. Do not enter passwords, recovery codes or other secrets in chat; filters cannot catch every sensitive value.

Type `/help` for commands, `/status` for status and `/doctor` for diagnostics. Use `/trace` after an answer to inspect its last reported source and any reported classifier labels or counters in this window. It is a limited diagnostic, not a complete model, network or action audit; scores, labels, token counts and reasons can be unavailable. Type `Manual:` before a question to search the installed guide when the manual route is available, and inspect its citation.

## Privacy, chat and action records

New accounts start with **Save completed conversations** and **Save completed action records** off. First-run setup and **Chat → Settings** show the actual choices. An upgrade preserves existing saved choices; older preference formats and identifiable legacy state retain their earlier enabled behavior. Turning a choice off affects new eligible records and does not delete old ones.

Saved chat is per account under `$XDG_STATE_HOME/herizon`, normally `~/.local/state/herizon`. Each session is limited to 64 messages and 64 KiB, dropping old complete exchanges as needed; there is no timed expiry. Commands, certain private text, action results and file-cited answers are excluded by the existing chat path. Working context can also exist in memory while a client runs. Drafts and personal notes are stored separately and may exist even with chat saving off.

Before a supported effect is dispatched, the service writes a pending action record for recovery even when completed-receipt retention is off. When that choice is off, a record is removed only after the outer result and nested receipt agree on an observed or failed outcome, or when cancelled before dispatch. Pending, uncertain, missing or mismatched outcomes remain for recovery. The store has a 256-record and 16 MiB limit and prunes only known-complete records. If protected records fill the store, new reservations fail instead of deleting them. There is no timed expiry.

Choose **Settings → Saved data: inspect or delete** to view supported records. Select a session and confirm **Delete this conversation** to remove its saved chat history. Draft links, draft files, notes, documents and action receipts remain. The separate confirmed `/forget ID` command removes saved chat and draft links, but not draft files or receipts. The action-record tab deletes reviewed known completed records together and leaves pending, uncertain and legacy records intact. Unrecognized records stop the operation; refresh if a snapshot changes. Since records have no reliable session association, per-session receipt deletion is unavailable.

These controls do not remove system logs, search indexes, other apps' state, backups or copies, and do not promise secure erasure of disk blocks. If an error interrupts deletion, refresh to see what remains. **Pause assistance** blocks new assistance requests and requests cancellation, but the service may remain running. Pause does not delete saved data.

## Document permissions and /find

Chat document access starts with no permitted folders. It is separate from native system search. In interactive Chat, inspect and change this account's document scope:

```text
/documents
/documents allow-search "/home/example/Documents/Invoices"
/documents allow-read "/home/example/Documents/Invoices"
/find invoice-reference
/documents revoke-read "/home/example/Documents/Invoices"
/documents revoke "/home/example/Documents/Invoices"
```

Replace the example with an absolute folder you own; quote paths containing spaces. `allow-search` permits supported filename search. `allow-read` separately permits local text reading and cited excerpts. Revoking read leaves filename permission; revoking the folder removes both. Folder identity is checked. Permission changes require an explicit interactive command. Revocation cannot retract an answer already displayed.

The current route reads bounded `.txt`, `.md`, `.csv` and `.log` files, skips various hidden and credential-like names, and can return partial results. Filters do not guarantee content is nonsensitive. PDF, office documents, images and other mounts are not supported by this route. Use the file manager for unsupported actions. Review cited paths and passages; a missing match does not prove no file exists.

This route handles its answer locally and does not send its document text to the language model or store extracted text in its own index or chat history. It stores folder grants and reads permitted file text in memory during a request. This narrow statement does not describe every other app or route. `/find` does not fall back to broader native search if the document route is unavailable.

## Review a document action

These interactive commands prepare a review; they do not perform the action:

```text
/documents propose-open "/home/example/Documents/Invoices/invoice.txt"
/documents propose-copy "/home/example/Documents/Invoices/invoice.txt" "copy.txt"
/documents propose-create "/home/example/Documents/Invoices" "new-folder"
```

Replace the example paths and names. Open and copy require a read grant for the source folder. Create requires a search grant for the exact named root plus separate action approval. Copy creates a new file in the source's verified parent folder; create makes one folder directly under the named granted root. Neither overwrites an existing entry. Eligible sources are same-owner, non-hidden, single-link UTF-8 `.txt`, `.md`, `.csv` or `.log` files of at most 262,144 bytes. Symlinks, mount crossings and credential-like names or content are refused; these filters do not guarantee all sensitive material is detected.

Review the exact source, full SHA-256, destination, collision status and proposed effect. In the same interactive window and conversation, type the displayed `/documents approve <16-hex-code>` within 60 seconds, or `/documents cancel <code>` to discard it. The code is one-use; an unrelated turn, pause, close, session switch, revoked grant or changed target invalidates the review. A durable receipt reservation is required before an effect. Approved open shows the verified snapshot as built-in read-only text and does not launch an external viewer. Copy uses anonymous atomic staging or refuses if unavailable. English requests matching supported named-action forms can prepare the same review; French action requests currently point to the explicit commands. Test these paths on the installed release.

## Native search scope

The **Herizon Search** system service has its own owner policy, index and scope. It can discover file metadata independently of Chat's `/documents` grants; allowing or revoking a Chat folder does not change the native index or owner policy. Open **Settings → Native search scope** or the search application's settings to inspect the current scope, exclusions and indexing state. An owner policy change is separate from opening the settings window and uses the system authorization flow. Check the effective policy afterward; an exclusion does not remove data from every other app.

## Actions, projects and terminal

Supported action previews describe a target and requested change. For example, `/plan open text editor` can present a proposal. Inspect it, follow the displayed review and confirmation flow, and cancel or deny if it is wrong. Some explicit routine application openings are handled as local shortcuts. A generated sentence is not proof an action happened. Document open, copy and folder creation use the separate review flow above; use the file manager for unsupported formats or locations.

Use `/goal` to describe a Python project, `/goals` to inspect status and `/review ID` to read a draft. `/save ID` and `/run ID` have separate reviews and confirmations. A draft is not a completed action, and a limited test does not prove a program is correct. Use non-sensitive sample input and review the destination. The `herizon` terminal command supports interactive chat; `man herizon` lists its options.

In a configured interactive Bash shell, **Shift+Tab** can open an insertion-only suggestion chooser. Selecting a suggestion inserts text; review it before pressing Enter. Standard Tab completion remains available. Configure integration in **Settings → Terminal and appearance**.

## Voice and language

Use the Chat microphone control to capture a short request, review and edit the transcript, then send explicitly. Audio availability depends on installed components, device, permissions and configuration. The separate Herizon Voice application may offer optional online research that sends a query to an external service. Review the displayed destination and text before choosing an online action. The RC3 audit did not exercise Voice, and RC4 microphone, denied-permission, local-only and online paths still need separate tests. Do not assume every Voice function is offline.

The desktop and this manual are in English. Other-language quick guides or answers do not establish complete translation coverage. French answers and other generated text need review by a fluent reader when accuracy matters.

## Optional NOCA picker

The optional NVIDIA controller is separate from ordinary desktop actions and may be unavailable. In Chat, open Audio controls and choose **Choose NOCA operation** to use the picker without a microphone; in interactive terminal chat use `:picker`. Select an offered operation, review the draft and choose whether to send it. Cancel discards the draft. The test uses an isolated test window, and editor inspection uses a separate blank Mousepad rather than your open documents.

For spoken review, use NOCA voice review or `:noca` with `herizon --voice`. Recognition may miss words such as “not”. Check both the transcript and the displayed action before sending; if either is wrong, discard it and use the manual picker. Speech alone does not approve an action.

## Performance and idle behavior

Open **Herizon Adaptive Performance** or run `herizon-performance status` to inspect the policy. Automatic mode considers available CPUs, memory, battery and reported temperature. On a four-available-core system in Auto without a constrained condition, the next local model start targets two model threads; constrained conditions may reduce this to one. The budget depends on the active profile and available CPUs.

The assistance session has a 60-second idle limit. Gaming mode, low memory or reported heat can select a 30-second effective idle target. Checks are periodic, so shutdown may occur later; active work is not an idle measurement. A later request may reload the model. This concerns managed model workers and does not mean the assistance service stopped. Missing sensors cannot trigger their corresponding optimization. Measure responsiveness and resource use on the installed machine.

## Software, updates and remote access

Open **Herizon App Packs** from the application menu, or run `herizon-app_pack_ui`, to review the catalog. The available Office, Creative, Development, Science and Cybersecurity packs depend on the installed build. Select a pack and review the proposed installation, dependencies and authorization prompt before proceeding. Herizon App Packs and Debian packages have different availability and update paths. A pack may need additional inputs or network access; verify offline installation and removal for the pack in question. Package installation may require administrator authorization and run package scripts. Check the publisher and proposed changes.

Back up personal files and settings to a separate location and verify the backup before upgrading. Use configured signed package sources, review proposed changes and stop on signature errors or unexpected removals. Restart if needed, then check `/etc/os-release`, package versions, files and settings. An RC3-to-RC4 upgrade and rollback require their own installed-system tests; signed configuration alone does not prove either succeeded.

New RC4 media is configured with an nftables inbound policy that drops unsolicited inbound traffic while permitting essential traffic; outbound traffic is allowed. SSH and Cockpit are disabled by default on the fresh image. An upgrade does not replace an existing firewall or change existing SSH or Cockpit choices. Check `systemctl status nftables`, `systemctl status ssh` and `systemctl status cockpit.socket`; an administrator can inspect active rules with `nft list ruleset`. Service state alone does not prove which firewall rules are effective. Configure remote access only when intended and recheck the installed role.

## Roles and troubleshooting

The installer offers Desktop, Mothership and Sidecar roles. Mothership and Sidecar require their own network, enrollment, authorization and hardware checks. A role does not establish that a remote node is trusted or connected. Back up data before installation or role changes.

If Chat is paused, resume it in the panel. If unavailable, use Retry and inspect `systemctl --user status herizon-assistance.service` from the graphical account. If the bubble is missing, open **Herizon Chat** from the menu and use **Home** while the bubble is focused. `df -h`, `free -h` and `uname -r` help inspect disk, memory and kernel. A connection error does not prove internet access.

If the microphone does not respond, check that an input device is present, selected, unmuted and permitted in the desktop audio settings; a headset or Bluetooth profile may not provide a usable microphone. If a document will not open, check the file type and whether a compatible application is installed. If an App Pack or update fails, read the reported error and check available space, required inputs and signatures before retrying. If the interface is larger than the screen, try the display settings and scroll the settings or setup panel; confirm changes and a usable display before keeping them.

Physical installation, firmware, graphics, audio, suspend, upgrades, recovery, multilingual quality and sustained workloads require tests on the actual release and hardware. Report issues at https://github.com/jarvist0254/herizon-linux/issues, omitting passwords and personal data.
