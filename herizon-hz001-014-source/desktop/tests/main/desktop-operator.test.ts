import { describe, expect, it } from "vitest";
import { IPC_CHANNELS } from "../../src/shared/contracts";
import { authorizedTaskIpcRequest, authorizedTaskImportIpcRequest, operatorIpcRequest } from "../../src/main/operator-ipc";

it("accepts nested Hugging Face catalog model tags without permitting traversal", () => {
  const route = "ollama:hf.co/sakamakismile/gemma-4-12B-coder-fable5-composer2.5-GGUF:gemma-4-12B-coder-fable5-composer2.5-Q4_K_M";
  expect(operatorIpcRequest("load-selected", route).body).toEqual({ route, confirm: true });
  expect(() => operatorIpcRequest("load-selected", "ollama:hf.co/../secret")).toThrow();
});

describe("Desktop operator IPC contract", () => {
  it("keeps lifecycle and status controls on the typed, token-free renderer bridge", () => {
    expect(IPC_CHANNELS).toContain("local-intelligence:desktop:status");
    expect(IPC_CHANNELS).toContain("local-intelligence:operator:load-selected");
    expect(IPC_CHANNELS).toContain("local-intelligence:operator:unload-selected");
    expect(IPC_CHANNELS).toContain("local-intelligence:operator:unload-all");
    expect(IPC_CHANNELS).toContain("local-intelligence:goals:projects");
    expect(IPC_CHANNELS).toContain("local-intelligence:goals:import");
  });

  it("maps renderer lifecycle calls to fixed authenticated gateway paths without accepting force", () => {
    expect(operatorIpcRequest("load-selected", "farm/arm:arm25")).toEqual({
      path: "/v1/desktop/operator/load-selected", body: { route: "farm/arm:arm25", confirm: true }
    });
    expect(operatorIpcRequest("unload-all")).toEqual({
      path: "/v1/desktop/operator/unload-all", body: { confirm: true }
    });
    expect(() => operatorIpcRequest("load-selected", "farm/arm:arm25", { force: true })).toThrow(/invalid/i);
    expect(() => operatorIpcRequest("unload-selected", "../token")).toThrow(/invalid/i);
  });

  it("admits an authorized task by registered project ID only", () => {
    const input = {
      objective: "Review the selected project",
      kind: "authorized_task",
      project_id: "project-123",
      request_key: "desktop-task-123",
      template: "python_edit_and_test",
      expected_artifacts: ["src/widget.py"],
      pytest_target: "tests/test_widget.py"
    };
    const request = authorizedTaskIpcRequest(input);
    expect(request).toEqual({
      path: "/v1/goals",
      body: {
        objective: "Review the selected project",
        kind: "authorized_task",
        project_id: "project-123",
        request_key: "desktop-task-123",
        route_hint: "auto",
        capabilities: ["discover", "read", "write", "test"],
        expected_artifacts: ["src/widget.py"],
        checks: [{ kind: "pytest", target: "tests/test_widget.py" }]
      }
    });
    expect(JSON.stringify(request.body)).not.toContain("root");
    expect(() => authorizedTaskIpcRequest({ ...input, root: "E:\\private" })).toThrow(/project id/i);
    expect(() => authorizedTaskIpcRequest({ ...input, capabilities: ["factory"] })).toThrow(/project id/i);
    expect(() => authorizedTaskIpcRequest({ ...input, expected_artifacts: ["../secret.py"] })).toThrow(/project-relative/i);
    expect(() => authorizedTaskIpcRequest({ ...input, pytest_target: "C:\\secret.py" })).toThrow(/project-relative/i);
    expect(authorizedTaskIpcRequest({ ...input, expected_artifacts: ["src\\widget.py", "src/widget.py"] }).body).toMatchObject({ expected_artifacts: ["src/widget.py"] });
  });

  it("imports operator artifacts without roots or handoff paths", () => {
    const digest = "a".repeat(64);
    const request = authorizedTaskImportIpcRequest({
      id: "task-1",
      reported_artifacts: { "src/widget.py": digest }
    });
    expect(request.path).toBe("/v1/goals/task-1/import");
    expect(request.body).toEqual({ reported_artifacts: { "src/widget.py": digest } });
    expect(JSON.stringify(request.body)).not.toContain("root");
    expect(() => authorizedTaskImportIpcRequest({
      id: "task-1",
      reported_artifacts: { "src/widget.py": digest },
      root: "E:\\private"
    })).toThrow(/task id/i);
    expect(() => authorizedTaskImportIpcRequest({
      id: "task-1",
      reported_artifacts: { "../secret.py": digest }
    })).toThrow(/project-relative/i);
  });

  it.each(["a.py.", "dir /a.py", "a.py:stream", "CON", "aux.txt", "COM1", "LPT9.log", " a.py", "a.py "])("rejects verifier-invalid Windows declaration %j", (path) => {
    const input = {
      objective: "Review the selected project", kind: "authorized_task", project_id: "project-123",
      request_key: "desktop-task-123", template: "python_edit_and_test",
      expected_artifacts: [path], pytest_target: "tests/test_widget.py"
    };
    expect(() => authorizedTaskIpcRequest(input)).toThrow(/project-relative/i);
  });

  it.each(["CONIN$", "conout$.txt", "COM¹.txt", "COM²", "com³.py", "LPT¹.txt", "LPT²", "lpt³.log", "CON .txt", "COM1 .py", "LPT9 .log", "AUX .txt", "NUL .md"])("rejects every additional verifier-reserved Windows declaration %j", (path) => {
    expect(() => authorizedTaskIpcRequest({
      objective: "Review the selected project", kind: "authorized_task", project_id: "project-123",
      request_key: "desktop-task-reserved", template: "python_edit_and_test",
      expected_artifacts: [path], pytest_target: "tests/test_widget.py"
    })).toThrow(/project-relative/i);
  });

  it.each(["CONX.txt", "COM0.txt", "COM4x.txt", "file¹.txt", "LPT0.txt"])("accepts legitimate Windows near-miss declaration %j", (path) => {
    expect(authorizedTaskIpcRequest({
      objective: "Review the selected project", kind: "authorized_task", project_id: "project-123",
      request_key: "desktop-task-near-miss", template: "python_edit_and_test",
      expected_artifacts: [path], pytest_target: "tests/test_widget.py"
    }).body).toMatchObject({ expected_artifacts: [path] });
  });

  it.each(["tests/test_widget.py.", "tests /test_widget.py", "tests/test_widget.py:stream", "tests/CON.py", "tests/aux.txt", "tests/CONIN$.py", "tests/Com¹.py", "tests/CON .txt"])("rejects a verifier-invalid pytest target %j", (pytest_target) => {
    expect(() => authorizedTaskIpcRequest({
      objective: "Review the selected project", kind: "authorized_task", project_id: "project-123",
      request_key: "desktop-task-pytest", template: "python_edit_and_test",
      expected_artifacts: ["src/widget.py"], pytest_target
    })).toThrow(/project-relative/i);
  });

  it("preserves an exact declared pytest node ID after validating its project-relative file", () => {
    const request = authorizedTaskIpcRequest({
      objective: "Review the selected project", kind: "authorized_task", project_id: "project-123",
      request_key: "desktop-task-node", template: "python_edit_and_test",
      expected_artifacts: ["src/widget.py"], pytest_target: "tests/test_widget.py::test_label"
    });
    expect(request.body).toMatchObject({ checks: [{ kind: "pytest", target: "tests/test_widget.py::test_label" }] });
  });
});
