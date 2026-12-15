import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { IPC_CHANNELS } from "../../src/shared/contracts";

const channels = [
  "local-intelligence:file-transactions:edit-source:load",
  "local-intelligence:file-transactions:edit-source:discard",
  "local-intelligence:file-transactions:prepare",
  "local-intelligence:file-transactions:execute",
  "local-intelligence:file-transactions:preview:discard",
  "local-intelligence:file-transactions:list",
  "local-intelligence:file-transactions:reconcile",
  "local-intelligence:file-transactions:recovery:options",
  "local-intelligence:file-transactions:recovery:prepare",
  "local-intelligence:file-transactions:recovery:execute",
  "local-intelligence:file-transactions:undo:prepare",
  "local-intelligence:file-transactions:undo:execute"
] as const;

describe("file transaction desktop bridge", () => {
  it("keeps a closed channel for each preview-gated operation", () => {
    for (const channel of channels) expect(IPC_CHANNELS).toContain(channel);
  });

  it("exposes a frozen semantic API without capability-bearing arguments", () => {
    const preload = readFileSync(path.resolve(__dirname, "../../src/preload/index.ts"), "utf8");
    expect(preload).toContain("fileTransactions: Object.freeze({");
    expect(preload).toContain('invoke<FileTransactionEditSourceResult>("local-intelligence:file-transactions:edit-source:load", input)');
    expect(preload).toContain('invoke<FileTransactionPreviewDiscardResult>("local-intelligence:file-transactions:edit-source:discard")');
    expect(preload).toContain('invoke<FileTransactionPrepareResult>("local-intelligence:file-transactions:prepare", input)');
    expect(preload).toContain('invoke<FileTransactionPublicRecord>("local-intelligence:file-transactions:execute", previewId)');
    expect(preload).toContain('invoke<FileTransactionPreviewDiscardResult>("local-intelligence:file-transactions:preview:discard", previewId)');
    expect(preload).toContain('invoke<FileTransactionReconcileResult>("local-intelligence:file-transactions:reconcile", input)');
    expect(preload).toContain('invoke<FileRecoveryOptionsResult>("local-intelligence:file-transactions:recovery:options", input)');
    expect(preload).toContain('invoke<FileRecoveryPrepareResult>("local-intelligence:file-transactions:recovery:prepare", input)');
    expect(preload).toContain('invoke<FileTransactionPublicRecord>("local-intelligence:file-transactions:recovery:execute", previewId)');
    expect(preload).toContain('invoke<FileTransactionPrepareResult>("local-intelligence:file-transactions:undo:prepare", input)');
    expect(preload).toContain('invoke<FileTransactionPublicRecord>("local-intelligence:file-transactions:undo:execute", previewId)');
    expect(preload).not.toMatch(/fileTransactions:[\s\S]{0,2600}(execution_grant|execution_session|step_token|authority_reference|native_path|anchor_digest|recovery_digest|initial_state|target_state)/);
  });

  it("checks the trusted main-window sender for every file transaction IPC handler", () => {
    const main = readFileSync(path.resolve(__dirname, "../../src/main/main.ts"), "utf8");
    for (const channel of channels) {
      const start = main.indexOf(`ipcMain.handle("${channel}"`);
      expect(start).toBeGreaterThanOrEqual(0);
      expect(main.slice(start, start + 300)).toContain("assertActionSender(event)");
    }
  });
});
