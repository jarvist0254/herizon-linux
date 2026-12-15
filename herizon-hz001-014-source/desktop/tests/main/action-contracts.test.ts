import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import {
  ActionContractError,
  parseActionReceipt,
  parseActionRequest
} from "../../src/shared/action-contracts";

const fixtureRoot = path.resolve(process.cwd(), "..", "tests", "fixtures", "herizon_actions", "v1");
const load = (name: string): unknown => JSON.parse(readFileSync(path.join(fixtureRoot, name), "utf8"));

describe("Herizon action contract v1", () => {
  it("parses the shared valid request with the same stable digest", () => {
    const request = parseActionRequest(load("valid-files-open.json"));
    expect(request.capability_id).toBe("files.open");
    expect(request.target.document_ref).toBe("approved/proposal.txt");
    expect(request.digest).toBe("d774d991a9b1c705a5252eb677934205657fddb2eda475ce851d621ff48f54e1");
    expect(request.toPublicObject()).toEqual(load("valid-files-open.json"));
    const publicJson = JSON.stringify(request.toPublicObject());
    expect(publicJson.toLowerCase()).not.toContain(".exe");
    expect(publicJson).not.toMatch(/[A-Za-z]:\\/);
  });

  it.each(["invalid-extra-executable.json", "invalid-traversal.json"])(
    "fails closed for %s",
    (name) => expect(() => parseActionRequest(load(name))).toThrow(ActionContractError)
  );

  it("rejects unknown versions and control characters", () => {
    const wrong = load("valid-files-open.json") as Record<string, unknown>;
    wrong.schema_version = "herizon.action/v2";
    expect(() => parseActionRequest(wrong)).toThrow(/version/i);

    const controlled = load("valid-files-open.json") as { requester: { id: string } };
    controlled.requester.id = "desktop\nmain";
    expect(() => parseActionRequest(controlled)).toThrow(ActionContractError);
  });

  it("binds observed success to the exact request", () => {
    const request = parseActionRequest(load("valid-files-open.json"));
    const receipt = parseActionReceipt(load("valid-observed-receipt.json"), request);
    expect(receipt.verification).toBe("PASS");
    expect(receipt.observation?.visible).toBe(true);
  });

  it("rejects forged and wrong-app success receipts", () => {
    const request = parseActionRequest(load("valid-files-open.json"));
    expect(() => parseActionReceipt(load("invalid-forged-pass.json"), request)).toThrow(ActionContractError);

    const forgedDigest = load("valid-observed-receipt.json") as { request_digest: string };
    forgedDigest.request_digest = "d".repeat(64);
    expect(() => parseActionReceipt(forgedDigest, request)).toThrow(/digest/i);

    const mismatch = load("valid-observed-receipt.json") as {
      observation: { app_id: string };
    };
    mismatch.observation.app_id = "adobe.acrobat";
    expect(() => parseActionReceipt(mismatch, request)).toThrow(/app/i);

    const wrongExecutable = load("valid-observed-receipt.json") as {
      observation: { executable_sha256: string };
    };
    wrongExecutable.observation.executable_sha256 = "e".repeat(64);
    expect(() => parseActionReceipt(wrongExecutable, request)).toThrow(/executable/i);
  });

  it("maps an uncertain action receipt to a partial parent task", () => {
    const request = parseActionRequest(load("valid-files-open.json"));
    const payload = load("valid-observed-receipt.json") as Record<string, unknown>;
    Object.assign(payload, {
      effect_state: "uncertain",
      observation: null,
      verification: "UNCERTAIN",
      error_code: "WINDOW_NOT_PROVED"
    });
    expect(parseActionReceipt(payload, request).taskPhase).toBe("partial");
  });

  it.each([
    ".", "approved/./proposal.txt", "approved//proposal.txt", "approved/proposal.txt/",
    "approved/proposal.txt:stream", "CON", "folder/CON .txt", "folder/LPT1.txt",
    "folder/trailing. "
  ])("rejects noncanonical or Windows-special document ref %j", (documentRef) => {
    const payload = load("valid-files-open.json") as { target: { document_ref: string } };
    payload.target.document_ref = documentRef;
    expect(() => parseActionRequest(payload)).toThrow(/document_ref/i);
  });

  it("rejects a lone Unicode surrogate before digesting", () => {
    const payload = load("valid-files-open.json") as { target: { document_ref: string } };
    payload.target.document_ref = "approved/bad\ud800.txt";
    expect(() => parseActionRequest(payload)).toThrow(/Unicode/i);
  });

  it("requires request binding even for a complete observed receipt", () => {
    expect(() => parseActionReceipt(load("valid-observed-receipt.json"))).toThrow(/authorized request/i);
  });

  it("uses strict RFC-3339 timestamps and accepts seven-digit Windows precision", () => {
    const request = parseActionRequest(load("valid-files-open.json"));
    const accepted = load("valid-observed-receipt.json") as { observation: { observed_at: string } };
    accepted.observation.observed_at = "2026-09-07T09:30:00.1234567Z";
    expect(parseActionReceipt(accepted, request).observation?.observed_at).toBe("2026-09-07T09:30:00.1234567Z");

    for (const invalid of [
      "September 7, 2026 09:30:00Z", "2026/09/07 09:30:00Z",
      "2026-02-30T09:30:00Z", "0099-09-07T09:30:00Z"
    ]) {
      const rejected = load("valid-observed-receipt.json") as { observation: { observed_at: string } };
      rejected.observation.observed_at = invalid;
      expect(() => parseActionReceipt(rejected, request)).toThrow(/RFC-3339/i);
    }

    const reversedTimes = load("valid-observed-receipt.json") as { observation: { observed_at: string } };
    reversedTimes.observation.observed_at = "2026-09-07T09:29:58.000Z";
    expect(() => parseActionReceipt(reversedTimes, request)).toThrow(/out of order/i);
  });

  it("changes the digest when a binding or file identity changes", () => {
    const original = parseActionRequest(load("valid-files-open.json"));
    const mutations: Array<[string, string, string]> = [
      ["target", "root_binding_digest", "5".repeat(64)],
      ["target", "app_binding_digest", "6".repeat(64)],
      ["target", "executable_sha256", "7".repeat(64)],
      ["precondition", "file_identity", "ntfs:00000001:0000000000000003"]
    ];
    for (const [section, field, replacement] of mutations) {
      const changed = load("valid-files-open.json") as Record<string, Record<string, unknown>>;
      changed[section]![field] = replacement;
      expect(parseActionRequest(changed).digest).not.toBe(original.digest);
    }
  });

  it("requires matching baseline evidence and no launch for already-present PASS", () => {
    const request = parseActionRequest(load("valid-files-open.json"));
    const payload = load("valid-observed-receipt.json") as {
      effect_state: string;
      observation: {
        launch_attempted_at: string | null;
        window_change: string;
        baseline_window_fingerprint: string | null;
        window_fingerprint: string;
      };
    };
    payload.effect_state = "already_present";
    payload.observation.launch_attempted_at = null;
    payload.observation.window_change = "already_present";
    payload.observation.baseline_window_fingerprint = payload.observation.window_fingerprint;
    expect(parseActionReceipt(payload, request).verification).toBe("PASS");

    payload.observation.baseline_window_fingerprint = "8".repeat(64);
    expect(() => parseActionReceipt(payload, request)).toThrow(/fingerprint/i);
  });

  it("requires new and changed window states to match baseline evidence", () => {
    const request = parseActionRequest(load("valid-files-open.json"));
    const newWithBaseline = load("valid-observed-receipt.json") as {
      observation: { baseline_window_fingerprint: string | null };
    };
    newWithBaseline.observation.baseline_window_fingerprint = "8".repeat(64);
    expect(() => parseActionReceipt(newWithBaseline, request)).toThrow(/new_window/i);

    const changedWithoutBaseline = load("valid-observed-receipt.json") as {
      observation: { window_change: string };
    };
    changedWithoutBaseline.observation.window_change = "changed_window";
    expect(() => parseActionReceipt(changedWithoutBaseline, request)).toThrow(/changed_window/i);

    const changed = load("valid-observed-receipt.json") as {
      observation: { window_change: string; baseline_window_fingerprint: string | null };
    };
    changed.observation.window_change = "changed_window";
    changed.observation.baseline_window_fingerprint = "8".repeat(64);
    expect(parseActionReceipt(changed, request).verification).toBe("PASS");
  });

  it("maps a cancelled action to a cancelled parent task", () => {
    const request = parseActionRequest(load("valid-files-open.json"));
    const payload = load("valid-observed-receipt.json") as Record<string, unknown>;
    Object.assign(payload, {
      effect_state: "cancelled",
      observation: null,
      verification: "FAIL",
      error_code: "OPERATOR_CANCELLED"
    });
    expect(parseActionReceipt(payload, request).taskPhase).toBe("cancelled");
  });
});
