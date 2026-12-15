import { createHash } from "node:crypto";
import { describe, expect, it, vi } from "vitest";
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
import {
  observeWindowsFileRecoveryState,
  startWindowsFileRecoveryHelper
} from "../../src/main/windows-file-recovery-helper";

const O = { sha256: "a".repeat(64), bytes: 3, mtime_ns: "100", file_identity: "fs:1:10" };
const N = { sha256: "b".repeat(64), bytes: 4, mtime_ns: "200", file_identity: "fs:1:11" };
const P = { sha256: "c".repeat(64), bytes: 5, mtime_ns: "300", file_identity: "fs:1:12" };
const NOW = Date.parse("2026-09-07T18:00:00.000Z");

function rootDigest(rootId: string, rootPath: string, fileIdentity: string) {
  return createHash("sha256").update(JSON.stringify({
    file_identity: fileIdentity, native_path: rootPath.toLowerCase(), root_id: rootId
  }), "utf8").digest("hex");
}

function base(options: {
  mode?: "apply" | "undo";
  intent: "finish" | "cancel";
  operation: "edit" | "copy" | "move" | "rename";
  policy: "none" | "refuse" | "replace";
  initial: RecoveryState;
  target: Record<RecoveryRole, unknown>;
  steps: RecoveryStep[];
}): any {
  const rootId = "project:recovery";
  const rootPath = "E:\\recovery";
  const rootIdentity = "fs:1:1";
  const bindings = Object.fromEntries(RECOVERY_ROLES.map((role) => [role, {
    root_id: rootId, document_ref: `${role}.bin`, native_path: `${rootPath}\\${role}.bin`,
    parent_components: []
  }]));
  if (options.operation === "edit") bindings.destination = null;
  const value: any = {
    schema_version: "herizon.files.recovery-execution-grant/v1",
    recovery_id: "recovery-0001", task_id: "task-0001", transaction_id: "transaction-0001",
    request_digest: "d".repeat(64),
    undo_digest: (options.mode ?? "apply") === "undo" ? "e".repeat(64) : null,
    mode: options.mode ?? "apply", intent: options.intent,
    operation: options.operation, destination_policy: options.policy,
    move_mode: options.operation === "move" ? "saga" : null,
    anchor_digest: "f".repeat(64),
    roots: [{ root_id: rootId, root_path: rootPath,
      root_binding_digest: rootDigest(rootId, rootPath, rootIdentity), file_identity: rootIdentity }],
    bindings, initial_state: options.initial, target_state: options.target,
    steps: options.steps,
    issued_at: new Date(NOW - 1_000).toISOString(),
    expires_at: new Date(NOW + 29_000).toISOString()
  };
  value.recovery_digest = fileRecoveryRecordDigest(value as FileRecoveryExecutionGrant);
  return value;
}

function target(values: Partial<Record<RecoveryRole, RecoveryRole>>) {
  return Object.fromEntries(RECOVERY_ROLES.map((role) => [
    role, values[role] === undefined ? null : { kind: "initial", role: values[role] }
  ]));
}

function state(values: Partial<RecoveryState>): RecoveryState {
  return Object.fromEntries(RECOVERY_ROLES.map((role) => [role, values[role] ?? null])) as RecoveryState;
}

function runStep(current: RecoveryState, step: RecoveryStep): RecoveryState {
  const after = structuredClone(current);
  if (step.kind === "stage_recovery_material") {
    after.stage = { sha256: step.material.sha256, bytes: step.material.bytes,
      mtime_ns: "900", file_identity: "fs:1:99" };
  } else if (step.kind === "rename_recovery_role") {
    const [from, , to] = step.transition.split("_") as [RecoveryRole, string, RecoveryRole];
    after[to] = after[from]; after[from] = null;
  } else if (step.kind === "remove_recovery_role") {
    after[step.role] = null;
  }
  return after;
}

describe("Windows file recovery contract", () => {
  it("accepts representative edit, refuse saga, and replace saga finish/cancel plans", () => {
    const edit = base({
      intent: "finish", operation: "edit", policy: "none", initial: state({ source: O }),
      target: { ...target({ source: "stage" }), source: { kind: "created_stage" } },
      steps: [
        { kind: "validate_recovery_state" },
        { kind: "stage_recovery_material", material: { kind: "content", sha256: N.sha256, bytes: N.bytes } },
        { kind: "rename_recovery_role", transition: "source_to_backup" },
        { kind: "rename_recovery_role", transition: "stage_to_source" },
        { kind: "remove_recovery_role", role: "backup" },
        { kind: "verify_recovery_state" }
      ]
    });
    expect(parseFileRecoveryExecutionGrant(edit, { nowMs: NOW }).steps).toHaveLength(6);

    const refuseSaga = base({
      intent: "finish", operation: "move", policy: "refuse",
      initial: state({ source: O, destination: N }),
      target: target({ destination: "destination" }),
      steps: [{ kind: "validate_recovery_state" },
        { kind: "remove_recovery_role", role: "source" },
        { kind: "verify_recovery_state" }]
    });
    expect(parseFileRecoveryExecutionGrant(refuseSaga, { nowMs: NOW }).intent).toBe("finish");

    const replaceSaga = base({
      intent: "cancel", operation: "move", policy: "replace",
      initial: state({ source: O, destination: N, backup: P }),
      target: target({ source: "source", destination: "backup" }),
      steps: [{ kind: "validate_recovery_state" },
        { kind: "rename_recovery_role", transition: "destination_to_quarantine" },
        { kind: "rename_recovery_role", transition: "backup_to_destination" },
        { kind: "remove_recovery_role", role: "quarantine" },
        { kind: "verify_recovery_state" }]
    });
    expect(parseFileRecoveryExecutionGrant(replaceSaga, { nowMs: NOW }).destination_policy)
      .toBe("replace");
  });

  it("rejects forged, overwriting, aliased, and unknown-artifact plans", () => {
    const valid = base({
      intent: "finish", operation: "move", policy: "refuse",
      initial: state({ source: O, destination: N }),
      target: target({ destination: "destination" }),
      steps: [{ kind: "validate_recovery_state" },
        { kind: "remove_recovery_role", role: "source" },
        { kind: "verify_recovery_state" }]
    });
    expect(() => parseFileRecoveryExecutionGrant({ ...valid, steps: [
      { kind: "validate_recovery_state" },
      { kind: "rename_recovery_role", transition: "source_to_foreign" },
      { kind: "verify_recovery_state" }
    ] }, { nowMs: NOW })).toThrow(/transition/);
    expect(() => parseFileRecoveryExecutionGrant({ ...valid, steps: [
      { kind: "validate_recovery_state" },
      { kind: "rename_recovery_role", transition: "source_to_destination" },
      { kind: "verify_recovery_state" }
    ] }, { nowMs: NOW })).toThrow(/collision refusing/);
    const aliased = structuredClone(valid);
    aliased.bindings.backup.native_path = aliased.bindings.stage.native_path;
    aliased.bindings.backup.document_ref = aliased.bindings.stage.document_ref;
    expect(() => parseFileRecoveryExecutionGrant(aliased, { nowMs: NOW })).toThrow(/aliased/);
    const unknown = structuredClone(valid);
    unknown.initial_state.stage = N;
    expect(() => parseFileRecoveryExecutionGrant(unknown, { nowMs: NOW })).toThrow(/target state|removal plan/);
    for (const invalidPath of [
      "\\\\server\\share\\recovery", "\\\\?\\E:\\recovery",
      "\\\\.\\PhysicalDrive0", "E:/recovery", "E:\\recovery\\..\\escape",
      "E:\\recovery\\file:stream", "E:\\recovery\\*.tmp"
    ]) {
      const invalid = structuredClone(valid);
      invalid.roots[0].root_path = invalidPath;
      expect(() => parseFileRecoveryExecutionGrant(invalid, { nowMs: NOW }))
        .toThrow(/absolute local Windows path|canonical/);
    }
    const badRole = structuredClone(valid);
    badRole.bindings.source.native_path = "\\\\?\\E:\\recovery\\source.bin";
    expect(() => parseFileRecoveryExecutionGrant(badRole, { nowMs: NOW }))
      .toThrow(/absolute local Windows path/);
    const badComponent = structuredClone(valid);
    badComponent.bindings.source.document_ref = "folder/source.bin";
    badComponent.bindings.source.native_path = "E:\\recovery\\folder\\source.bin";
    badComponent.bindings.source.parent_components = [{
      document_ref: "folder", kind: "directory", file_identity: "not-a-file-id"
    }];
    expect(() => parseFileRecoveryExecutionGrant(badComponent, { nowMs: NOW }))
      .toThrow(/component identity/);

    const driveRoot = structuredClone(valid);
    driveRoot.roots[0].root_path = "E:\\";
    driveRoot.roots[0].root_binding_digest = rootDigest(
      driveRoot.roots[0].root_id, driveRoot.roots[0].root_path,
      driveRoot.roots[0].file_identity
    );
    for (const role of RECOVERY_ROLES) {
      if (driveRoot.bindings[role] !== null) {
        driveRoot.bindings[role].native_path = `E:\\${driveRoot.bindings[role].document_ref}`;
      }
    }
    driveRoot.recovery_digest = fileRecoveryRecordDigest(driveRoot);
    expect(parseFileRecoveryExecutionGrant(driveRoot, { nowMs: NOW }).roots[0].root_path)
      .toBe("E:\\");
  });

  it("reparses immutable state and plan before starting the native helper", async () => {
    const valid = base({
      intent: "finish", operation: "move", policy: "refuse",
      initial: state({ source: O, destination: N }),
      target: target({ destination: "destination" }),
      steps: [{ kind: "validate_recovery_state" },
        { kind: "remove_recovery_role", role: "source" },
        { kind: "verify_recovery_state" }]
    });
    valid.issued_at = new Date(Date.now() - 1_000).toISOString();
    valid.expires_at = new Date(Date.now() + 29_000).toISOString();
    valid.recovery_digest = fileRecoveryRecordDigest(valid);
    const altered = structuredClone(valid);
    altered.initial_state.source.mtime_ns = "101";
    const spawn = vi.fn();
    await expect(startWindowsFileRecoveryHelper(altered, { spawn: spawn as never }))
      .rejects.toThrow(/digest does not match/);
    expect(spawn).not.toHaveBeenCalled();
    await expect(observeWindowsFileRecoveryState(altered, altered.initial_state))
      .rejects.toThrow(/digest does not match/);
  });

  it("records every exact transition before permitting the next mutation", async () => {
    const bytes = Buffer.from("next");
    const raw = base({
      intent: "finish", operation: "edit", policy: "none", initial: state({ source: O }),
      target: { ...target({}), source: { kind: "created_stage" } },
      steps: [{ kind: "validate_recovery_state" },
        { kind: "stage_recovery_material", material: {
          kind: "content", sha256: createHash("sha256").update(bytes).digest("hex"), bytes: bytes.length
        } },
        { kind: "rename_recovery_role", transition: "source_to_backup" },
        { kind: "rename_recovery_role", transition: "stage_to_source" },
        { kind: "remove_recovery_role", role: "backup" },
        { kind: "verify_recovery_state" }]
    });
    const grant = parseFileRecoveryExecutionGrant(raw, { nowMs: NOW });
    const order: string[] = [];
    let current = structuredClone(grant.initial_state);
    const result = await executeWindowsFileRecovery(raw, {
      nowMs: () => NOW,
      startHelper: async () => ({ helperSessionId: "1".repeat(32),
        runStep: async (ordinal, step, content) => {
          order.push(`run:${ordinal}`);
          if (step.kind === "stage_recovery_material") expect(Buffer.from(content!)).toEqual(bytes);
          const before = structuredClone(current); current = runStep(current, step);
          return { ordinal, step, before, after: structuredClone(current) };
        }, close: async () => { order.push("close"); } }),
      claimRecovery: async () => ({ state: "recovering", execution_claimed: true, execution_session: "s".repeat(43) }),
      readyStep: async (_g, _s, ordinal) => { order.push(`ready:${ordinal}`); return { state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43) }; },
      permitStep: async (_g, _s, _t, ordinal) => { order.push(`permit:${ordinal}`); return { state: "running" }; },
      fetchMaterial: async () => ({ sha256: createHash("sha256").update(bytes).digest("hex"), bytes: bytes.length, content_base64: bytes.toString("base64") }),
      recordStep: async (_g, _s, _t, receipt) => { order.push(`record:${receipt.ordinal}`); },
      observeState: async () => structuredClone(current),
      recordReceipt: async (_g, _s, receipt) => receipt
    });
    expect(result).toMatchObject({ effect_state: "recovered", verification: "PASS" });
    expect(order.indexOf("record:2")).toBeLessThan(order.indexOf("permit:3"));
    expect(order.indexOf("record:3")).toBeLessThan(order.indexOf("permit:4"));
  });

  it("reports uncertainty after dispatch and never starts a later step when recording fails", async () => {
    const raw = base({
      intent: "finish", operation: "move", policy: "refuse",
      initial: state({ source: O, destination: N }), target: target({ destination: "destination" }),
      steps: [{ kind: "validate_recovery_state" },
        { kind: "remove_recovery_role", role: "source" },
        { kind: "verify_recovery_state" }]
    });
    let current = state({ source: O, destination: N });
    const permits: number[] = [];
    const result = await executeWindowsFileRecovery(raw, {
      nowMs: () => NOW,
      startHelper: async () => ({ helperSessionId: "1".repeat(32), runStep: async (ordinal, step) => {
        const before = current; current = runStep(current, step); return { ordinal, step, before, after: current };
      }, close: async () => undefined }),
      claimRecovery: async () => ({ state: "recovering", execution_claimed: true, execution_session: "s".repeat(43) }),
      readyStep: async (_g, _s, ordinal) => ({ state: "ready", permit_claimed: true, step_token: String(ordinal).repeat(43) }),
      permitStep: async (_g, _s, _t, ordinal) => { permits.push(ordinal); return { state: "running" }; },
      recordStep: async (_g, _s, _t, receipt) => { if (receipt.ordinal === 1) throw new Error("lost store"); },
      observeState: vi.fn(),
      recordReceipt: async (_g, _s, receipt) => receipt
    });
    expect(result).toMatchObject({ effect_state: "uncertain", verification: "UNCERTAIN" });
    expect(permits).toEqual([0, 1]);
  });
});
