# Herizon presence — status (September 7, 2026)

**Controlling roadmap:** `C:\Users\user\Desktop\JARVIS.md` Revision 41  
**Implementation tree:** `E:\python_gpu\jarvis_staging\20260906\local_ai_farm-source`  
**Launch:** `C:\Users\user\Desktop\Start-Herizon.ps1`  
**Verdict:** **PARTIAL HUD / HZ-015 DEVELOPMENT IN PROGRESS.** The running HUD and installed package are not an OS, Windows manager, or business/email agent. A separate isolated branch now implements scoped file transactions but is not deployed.

the owner's read is the product read: we can barely open files. Presence polish does not close U11 / U23 / U26.

## Shipped in this isolated slice

| Feature | State |
|---|---|
| Electron Herizon (main chat, Presence, mini, tray) | Working from isolated `desktop/` |
| Piper TTS (Ryan / Lessac) + faster-whisper ASR | Working; Stop talking kills Piper; exec-summary speech |
| Team avatars (Lead / Reviewer / Scout) | Colors, per-bot bubbles, mouths closed unless TTS playing |
| Mini follows loaded recipe size | Two-model team shows two busts, not a leftover Scout |
| Desktop file find/read | Bounded Known Folder |
| PDF open in Acrobat.exe | Desktop PDFs only; not Explorer-wide |
| Address one bot (`Scout`, `Reviewer`, `Lee`) | Regex + run-index |
| Empty Lead no longer fails the whole turn | Skip and continue teammates |
| Live gateway identity/recipe copies | `E:\python_gpu\local_ai_farm\li\herizon_identity.py`, `server/conversation_recipe.py` |

## Explicitly not shipped

- Open/move/rename files outside Desktop
- List, focus, or close Windows windows
- Launch arbitrary apps, change Settings, manage services
- Read or send email from Herizon
- Calendar, invoices, ads, CRM, “run the business”
- Packaged `Local Intelligence.exe` rebuild for this HUD
- Equal-quality team models (Reviewer slot is the good one on arm12)

## Isolated HZ-015 progress

The September 7 worktree implements previewed edit/copy/move/rename, explicit replace, verified undo, conflict preservation and five-role recovery. Named native controls pass. Recovery lifecycle and lineage fixes now pass the owner's focused suite; independent audit, discriminating material/two-root coverage and a disposable installed-package run remain open. See `docs/verification/2026-09-07-herizon-hz015-progress.md` for the measured boundary.

## Next work (do this order)

1. Close HZ-015 recovery lifecycle findings and rerun the stable-source suites.
2. Complete disposable installed-package file-transaction acceptance.
3. Continue HZ-016 clipboard/notifications/settings and the remaining Windows slice in roadmap order.
4. Keep mail/send work behind its later account-authority and confirmation gates.

Until then, call it a **local talking companion**, not JARVIS-the-OS.
