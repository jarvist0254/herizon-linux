# HZ015 visible file-transaction acceptance

**Current checkpoint (2026-09-07 16:00 ET):** the source-mode copy/undo workflow below is historical evidence. The current HZ-015 implementation adds edit, rename, same-volume move, explicit replace, cross-volume move and recovery, so that earlier run cannot certify the present source. The guarded installed suite now lives in `installed-file-transactions.windows.spec.ts`; its seven fixture/authority guards pass, but its real install-and-operate test is still `NOT_CHECKED` until a fresh disposable NSIS is built.

`file-transactions.spec.ts` launches Electron against the real authenticated action gateway with a disposable selected root, SQLite database, and Electron `userData` directory. It visibly verifies preview-before-effect, explicit copy-preview cancellation, confirmed copy, exact source and destination bytes, file identity behavior, confirmed undo, destination deletion, and exact source byte and identity restoration.

Run it on Windows after building the desktop package:

```powershell
$env:HERIZON_REAL_ACTION_TEST='1'
npx playwright test tests/e2e/file-transactions.spec.ts --workers=1
```

Set `HERIZON_PACKAGED_EXECUTABLE` to an isolated unpacked executable to exercise the full confirmed undo path. The test also supplies the packaged E2E sentinel and retains the disposable gateway, selected root, database, and `userData` directory:

```powershell
$env:HERIZON_REAL_ACTION_TEST='1'
$env:HERIZON_PACKAGED_EXECUTABLE='release/win-unpacked/Local Intelligence.exe'
npx playwright test tests/e2e/file-transactions.spec.ts --workers=1
```

An initial isolated source-mode run on 2026-09-07 reached the undo preview but reported `File undo helper could not start`. At that point `src/main/windows-file-undo-helper.ts` was newer than the compiled helper in `dist/main`. After `npm run dist` rebuilt both main output and the unpacked executable, the full copy-then-undo acceptance passed in both source mode and from `release/win-unpacked/Local Intelligence.exe`. Keep the source-mode and packaged runs paired when helper source has changed so stale compiled main output cannot be mistaken for a native undo failure.

## Current installed acceptance command

Build a unique disposable installer only after the final source and tests are stable:

```powershell
npx electron-builder --config electron-builder.installed-e2e.yml --win nsis
$env:HERIZON_REAL_INSTALLED_ACTION_TEST='1'
$env:HERIZON_INSTALLED_E2E_INSTALLER=(Resolve-Path 'release-installed-e2e/Local-Intelligence-Disposable-Acceptance-0.1.0-x64.exe')
npx playwright test tests/e2e/installed-file-transactions.windows.spec.ts --workers=1
```

Acceptance requires the installed executable and visible UI, exact bytes and identities, explicit previews, cancel-with-no-effect, apply/undo for every admitted operation, cross-volume restoration, public-value redaction, uninstall and zero disposable residue. A passing source run or fixture guards alone is insufficient.
