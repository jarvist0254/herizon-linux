import { createHash } from "node:crypto";
import {
  existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync,
  statSync, writeFileSync
} from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import {
  RECOVERY_ROLES,
  fileRecoveryRecordDigest,
  parseFileRecoveryExecutionGrant,
  type FileRecoveryExecutionGrant,
  type RecoveryRole,
  type RecoveryState,
  type RecoveryStep
} from "../../src/main/windows-file-recovery";
import { executeWindowsFileRecovery } from "../../src/main/windows-file-recovery-executor";
import { startWindowsFileRecoveryHelper } from "../../src/main/windows-file-recovery-helper";

const enabled = process.platform === "win32" && process.env.HERIZON_REAL_RECOVERY_TEST === "1";
const suite = enabled ? describe : describe.skip;

function fact(file: string) {
  const value = statSync(file, { bigint: true });
  return { sha256: createHash("sha256").update(readFileSync(file)).digest("hex"),
    bytes: Number(value.size), mtime_ns: value.mtimeNs.toString(),
    file_identity: `fs:${value.dev.toString(16)}:${value.ino.toString(16)}` };
}
function identity(file: string) {
  const value = statSync(file, { bigint: true });
  return `fs:${value.dev.toString(16)}:${value.ino.toString(16)}`;
}
function roleState(values: Partial<RecoveryState>): RecoveryState {
  return Object.fromEntries(RECOVERY_ROLES.map((role) => [role, values[role] ?? null])) as RecoveryState;
}
function target(values: Partial<Record<RecoveryRole, RecoveryRole | "created">>) {
  return Object.fromEntries(RECOVERY_ROLES.map((role) => [role,
    values[role] === undefined ? null : values[role] === "created"
      ? { kind: "created_stage" } : { kind: "initial", role: values[role] }
  ]));
}
function binding(root: string, rootId: string, reference: string | null) {
  if (reference === null) return null;
  const parts = reference.split("/");
  return { root_id: rootId, document_ref: reference,
    native_path: path.join(root, ...parts),
    parent_components: parts.slice(0, -1).map((_, index) => {
      const document_ref = parts.slice(0, index + 1).join("/");
      return { document_ref, kind: "directory", file_identity: identity(path.join(root, ...parts.slice(0, index + 1))) };
    }) };
}
function grant(options: {
  root: string; mode?: "apply" | "undo"; intent: "finish" | "cancel";
  operation: "edit" | "copy" | "move" | "rename"; policy: "none" | "refuse" | "replace";
  refs: Record<RecoveryRole, string | null>; initial: RecoveryState;
  target: Record<RecoveryRole, unknown>; steps: RecoveryStep[]; expiresMs?: number;
}) {
  const rootId = "project:native-recovery", rootIdentity = identity(options.root);
  const value: any = {
    schema_version: "herizon.files.recovery-execution-grant/v1",
    recovery_id: `recovery-${createHash("sha256").update(options.root).digest("hex").slice(0, 20)}`,
    task_id: "task-native-recovery", transaction_id: "transaction-native-recovery",
    request_digest: "a".repeat(64), undo_digest: (options.mode ?? "apply") === "undo" ? "b".repeat(64) : null,
    mode: options.mode ?? "apply", intent: options.intent, operation: options.operation,
    destination_policy: options.policy, move_mode: options.operation === "move" ? "saga" : null,
    anchor_digest: "c".repeat(64),
    roots: [{ root_id: rootId, root_path: options.root,
      root_binding_digest: createHash("sha256").update(JSON.stringify({
        file_identity: rootIdentity, native_path: options.root.toLowerCase(), root_id: rootId
      })).digest("hex"), file_identity: rootIdentity }],
    bindings: Object.fromEntries(RECOVERY_ROLES.map((role) => [role,
      binding(options.root, rootId, options.refs[role])])),
    initial_state: options.initial, target_state: options.target, steps: options.steps,
    issued_at: new Date(Date.now() - 100).toISOString(),
    expires_at: new Date(Date.now() + (options.expiresMs ?? 29_900)).toISOString()
  };
  value.recovery_digest = fileRecoveryRecordDigest(value as FileRecoveryExecutionGrant);
  return parseFileRecoveryExecutionGrant(value);
}

async function execute(value: FileRecoveryExecutionGrant, content?: Buffer) {
  const steps: string[] = [];
  return executeWindowsFileRecovery(value, {
    claimRecovery: async () => ({ state: "recovering", execution_claimed: true, execution_session: "s".repeat(43) }),
    readyStep: async (_g, _s, ordinal) => ({ state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43) }),
    permitStep: async () => ({ state: "running" }),
    fetchMaterial: async () => ({ sha256: createHash("sha256").update(content!).digest("hex"), bytes: content!.length, content_base64: content!.toString("base64") }),
    recordStep: async (_g, _s, _t, receipt) => { steps.push(receipt.step.kind); },
    recordReceipt: async (_g, _s, receipt) => ({ receipt, steps })
  });
}

suite("real Windows file recovery helper", () => {
  for (const mode of ["apply", "undo"] as const) {
    it(`finishes a recoverable edit ${mode} with exact barriers`, async () => {
      const root = mkdtempSync(path.join(os.tmpdir(), `herizon-recovery-edit-${mode}-`));
      mkdirSync(path.join(root, "work"));
      const source = path.join(root, "work", "source.txt");
      const stage = path.join(root, "work", "stage.tmp");
      const backup = path.join(root, "work", "backup.tmp");
      const quarantine = path.join(root, "work", "quarantine.tmp");
      const before = Buffer.from(mode === "apply" ? "before" : "edited");
      const after = Buffer.from(mode === "apply" ? "edited" : "before");
      writeFileSync(source, before);
      try {
        const value = grant({ root, mode, intent: "finish", operation: "edit", policy: "none",
          refs: { source: "work/source.txt", destination: null, stage: "work/stage.tmp",
            backup: "work/backup.tmp", quarantine: "work/quarantine.tmp" },
          initial: roleState({ source: fact(source) }), target: target({ source: "created" }),
          steps: [{ kind: "validate_recovery_state" },
            { kind: "stage_recovery_material", material: { kind: "content", sha256: createHash("sha256").update(after).digest("hex"), bytes: after.length } },
            { kind: "rename_recovery_role", transition: "source_to_backup" },
            { kind: "rename_recovery_role", transition: "stage_to_source" },
            { kind: "remove_recovery_role", role: "backup" },
            { kind: "verify_recovery_state" }]
        });
        const result = await execute(value, after);
        expect(result.receipt).toMatchObject({ effect_state: "recovered", verification: "PASS" });
        expect(result.steps).toEqual([
          "validate_recovery_state", "stage_recovery_material", "rename_recovery_role",
          "rename_recovery_role", "remove_recovery_role", "verify_recovery_state"
        ]);
        expect(readFileSync(source)).toEqual(after);
        expect([stage, backup, quarantine].some(existsSync)).toBe(false);
      } finally { rmSync(root, { recursive: true, force: true }); }
    }, 60_000);
  }

  it("finishes a refuse saga and cancels a replace saga without losing either object", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-recovery-sagas-"));
    mkdirSync(path.join(root, "work"));
    const source = path.join(root, "work", "source.bin"), destination = path.join(root, "work", "destination.bin");
    const backup = path.join(root, "work", "backup.bin"), quarantine = path.join(root, "work", "quarantine.bin");
    writeFileSync(source, "source"); writeFileSync(destination, "published");
    try {
      const finish = grant({ root, intent: "finish", operation: "move", policy: "refuse",
        refs: { source: "work/source.bin", destination: "work/destination.bin", stage: "work/stage.bin", backup: null, quarantine: null },
        initial: roleState({ source: fact(source), destination: fact(destination) }), target: target({ destination: "destination" }),
        steps: [{ kind: "validate_recovery_state" }, { kind: "remove_recovery_role", role: "source" }, { kind: "verify_recovery_state" }]
      });
      expect((await execute(finish)).receipt.effect_state).toBe("recovered");
      expect(existsSync(source)).toBe(false);

      writeFileSync(source, "source"); writeFileSync(backup, "old-destination");
      const oldFact = fact(backup), sourceFact = fact(source), publishedFact = fact(destination);
      const cancel = grant({ root, intent: "cancel", operation: "move", policy: "replace",
        refs: { source: "work/source.bin", destination: "work/destination.bin", stage: "work/stage.bin", backup: "work/backup.bin", quarantine: "work/quarantine.bin" },
        initial: roleState({ source: sourceFact, destination: publishedFact, backup: oldFact }),
        target: target({ source: "source", destination: "backup" }),
        steps: [{ kind: "validate_recovery_state" },
          { kind: "rename_recovery_role", transition: "destination_to_quarantine" },
          { kind: "rename_recovery_role", transition: "backup_to_destination" },
          { kind: "remove_recovery_role", role: "quarantine" },
          { kind: "verify_recovery_state" }]
      });
      expect((await execute(cancel)).receipt.effect_state).toBe("recovered");
      expect(readFileSync(source, "utf8")).toBe("source");
      expect(readFileSync(destination, "utf8")).toBe("old-destination");
      expect(fact(destination).file_identity).toBe(oldFact.file_identity);
      expect(existsSync(backup) || existsSync(quarantine)).toBe(false);
    } finally { rmSync(root, { recursive: true, force: true }); }
  }, 60_000);

  it("refuses unknown artifacts, collisions, external writes, and parent swaps", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-recovery-controls-"));
    mkdirSync(path.join(root, "work"));
    const source = path.join(root, "work", "source.bin"), destination = path.join(root, "work", "destination.bin");
    const stage = path.join(root, "work", "stage.bin");
    writeFileSync(source, "source");
    try {
      const collision = grant({ root, intent: "finish", operation: "rename", policy: "refuse",
        refs: { source: "work/source.bin", destination: "work/destination.bin", stage: "work/stage.bin", backup: null, quarantine: null },
        initial: roleState({ source: fact(source) }), target: target({ destination: "source" }),
        steps: [{ kind: "validate_recovery_state" }, { kind: "rename_recovery_role", transition: "source_to_destination" }, { kind: "verify_recovery_state" }]
      });
      const helper = await startWindowsFileRecoveryHelper(collision);
      expect(() => writeFileSync(source, "hostile")).toThrow();
      expect(() => renameSync(path.join(root, "work"), path.join(root, "swapped"))).toThrow();
      await helper.runStep(0, collision.steps[0]);
      writeFileSync(destination, "collision");
      await expect(helper.runStep(1, collision.steps[1])).rejects.toMatchObject({ mayHaveMutated: true });
      await helper.close().catch(() => undefined);
      expect(readFileSync(source, "utf8")).toBe("source");
      expect(readFileSync(destination, "utf8")).toBe("collision");

      rmSync(destination); writeFileSync(stage, "foreign");
      const unknown = grant({ root, intent: "finish", operation: "rename", policy: "refuse",
        refs: { source: "work/source.bin", destination: "work/destination.bin", stage: "work/stage.bin", backup: null, quarantine: null },
        initial: roleState({ source: fact(source) }), target: target({ destination: "source" }),
        steps: [{ kind: "validate_recovery_state" }, { kind: "rename_recovery_role", transition: "source_to_destination" }, { kind: "verify_recovery_state" }]
      });
      await expect(startWindowsFileRecoveryHelper(unknown)).rejects.toThrow();
    } finally { rmSync(root, { recursive: true, force: true }); }
  }, 60_000);

  it("refuses a mutating control after the recovery grant expires", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "herizon-recovery-expiry-"));
    mkdirSync(path.join(root, "work"));
    const source = path.join(root, "work", "source.bin");
    const destination = path.join(root, "work", "destination.bin");
    writeFileSync(source, "source");
    try {
      const value = grant({ root, intent: "finish", operation: "rename", policy: "refuse",
        refs: { source: "work/source.bin", destination: "work/destination.bin",
          stage: null, backup: null, quarantine: null },
        initial: roleState({ source: fact(source) }), target: target({ destination: "source" }),
        steps: [{ kind: "validate_recovery_state" },
          { kind: "rename_recovery_role", transition: "source_to_destination" },
          { kind: "verify_recovery_state" }],
        expiresMs: 2_000
      });
      const helper = await startWindowsFileRecoveryHelper(value);
      await helper.runStep(0, value.steps[0]);
      await new Promise((resolve) => setTimeout(
        resolve, Math.max(0, Date.parse(value.expires_at) - Date.now() + 75)
      ));
      await expect(helper.runStep(1, value.steps[1]))
        .rejects.toMatchObject({ errorCode: "NATIVE_RECOVERY_REJECTED", mayHaveMutated: true });
      await helper.close().catch(() => undefined);
      expect(readFileSync(source, "utf8")).toBe("source");
      expect(existsSync(destination)).toBe(false);
    } finally { rmSync(root, { recursive: true, force: true }); }
  }, 60_000);
});
