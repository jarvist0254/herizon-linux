import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import { WindowsFileTransactionService } from "../../src/main/windows-file-transaction-service";
import { parseFileTransactionRequest } from "../../src/shared/file-transaction-contracts";

const NOW = Date.parse("2026-09-07T18:00:05.000Z");
const sourceFact = {
  sha256: createHash("sha256").update("source").digest("hex"),
  bytes: 6, mtime_ns: "1788804000000000000", file_identity: "fs:1:20"
};
const destinationFact = {
  sha256: createHash("sha256").update("old destination").digest("hex"),
  bytes: 15, mtime_ns: "1788804000000000001", file_identity: "fs:1:30"
};

describe("explicit replace public bridge acceptance", () => {
  it("forwards an explicit semantic replace policy and redacts private preimage material", async () => {
    const request = {
      schema_version: "herizon.files.transaction/v1",
      transaction_id: "transaction-replace-copy-0001", task_id: "task-replace-copy-0001",
      request_key: "replace-copy-0001", capability_id: "files.transaction",
      requester: { kind: "operator_ui", id: "desktop-main" },
      authority: {
        reference: "authority:private", root_ids: ["project:root"], effect: "write_files"
      },
      operation: "copy",
      source: {
        root_id: "project:root", root_binding_digest: "1".repeat(64),
        document_ref: "source.bin", selection_id: "selection:replace-source-0001",
        precondition: sourceFact
      },
      destination: {
        root_id: "project:root", root_binding_digest: "1".repeat(64),
        document_ref: "destination.bin", policy: "replace",
        precondition: { kind: "present", file: destinationFact }
      },
      edit: null, timeout_ms: 10_000
    };
    const digest = parseFileTransactionRequest(request).digest;
    const steps = [
      "validate_source", "copy_stage", "validate_destination",
      "checkpoint_destination", "park_destination", "publish_destination",
      "verify_postimage"
    ];
    const calls: Array<{ path: string; body?: any }> = [];
    const gateway = {
      request: async (path: string, init?: RequestInit) => {
        const body = init?.body ? JSON.parse(String(init.body)) : undefined;
        calls.push({ path, body });
        if (path === "/v1/goals/actions/select") {
          return {
            selection: {
              ...request.source, selected_at: "2026-09-07T18:00:00.000Z"
            },
            applications: []
          };
        }
        return {
          allowed: true, admitted: true, task: { id: request.task_id },
          transaction: {
            transaction_id: request.transaction_id, task_id: request.task_id,
            request_key: request.request_key, request_sha256: digest, state: "prepared",
            request: {
              ...request,
              authority: { root_ids: request.authority.root_ids, effect: "write_files" }
            },
            result: null, undo_request: null, undo_request_sha256: null,
            undo_receipt: null, undo_created_at: null,
            undo_available: false, undo_unavailable_reason: null,
            created_at: 1, updated_at: 1
          },
          steps: steps.map((kind, ordinal) => ({ ordinal, kind, state: "planned", intent: {} })),
          execution_grant: {
            schema_version: "herizon.files.execution-grant/v1", request,
            request_digest: digest,
            roots: [{
              root_id: "project:root", root_path: "E:\\replace-root",
              root_binding_digest: "1".repeat(64), file_identity: "fs:1:10"
            }],
            source_path: "E:\\replace-root\\source.bin",
            destination_path: "E:\\replace-root\\destination.bin",
            source_components: [{ document_ref: "source.bin", kind: "file", file_identity: "fs:1:20" }],
            destination_components: [], move_mode: null,
            issued_at: "2026-09-07T18:00:00.000Z",
            expires_at: "2026-09-07T18:00:10.000Z"
          }
        };
      }
    };
    const service = new WindowsFileTransactionService(gateway, {
      nowMs: () => NOW, createPreviewId: () => "preview:replace-copy-0001"
    });

    const result = await service.prepare(7, {
      request_key: request.request_key,
      objective: "Replace the destination with a copy",
      conversation_id: "conversation-0001", operation: "copy",
      source: { root_id: "project:root", document_ref: "source.bin" },
      destination: { root_id: "project:root", document_ref: "destination.bin" },
      collision_policy: "replace", timeout_ms: 10_000
    } as unknown);

    expect(calls[1]!.body.destination).toEqual({
      root_id: "project:root", document_ref: "destination.bin", policy: "replace"
    });
    expect(result.preview).toMatchObject({
      kind: "apply", operation: "copy", collision_policy: "replace",
      steps: steps.map((kind, ordinal) => ({ ordinal, kind }))
    });
    const publicJson = JSON.stringify(result);
    expect(publicJson).not.toContain("authority:private");
    expect(publicJson).not.toContain("E:\\replace-root");
    expect(publicJson).not.toContain("herizon.files.execution-grant/v1");
  });
});
