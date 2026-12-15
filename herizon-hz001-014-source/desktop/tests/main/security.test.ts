import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import {
  browserWindowOptions, isAllowedExternalUrl, isRendererPath, resolveGatewayTokenPath
} from "../../src/main/security";
import { GatewayClient, redactGatewayError } from "../../src/main/gateway-client";
import { IPC_CHANNELS } from "../../src/shared/contracts";

describe("native security boundary", () => {
  it("allows an alternate loopback gateway only behind the explicit test constructor gate", () => {
    expect(() => new GatewayClient({ baseUrl: "http://127.0.0.1:49152", token: "test" })).toThrow(/fixed loopback/i);
    expect(new GatewayClient({ baseUrl: "http://127.0.0.1:49152", token: "test", allowTestPort: true }).toJSON()).toEqual({ kind: "GatewayClient" });
    expect(() => new GatewayClient({ baseUrl: "http://localhost:49152", token: "test", allowTestPort: true })).toThrow(/loopback/i);
  });
  it("locks the BrowserWindow and loads a fixed preload", () => {
    const options = browserWindowOptions("C:\\app\\preload.js");
    expect(options.webPreferences).toMatchObject({
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      preload: "C:\\app\\preload.js"
    });
    expect(options.minWidth).toBeGreaterThanOrEqual(900);
    expect(options.minHeight).toBeGreaterThanOrEqual(640);
  });

  it("allows only non-local HTTPS external links and clean renderer paths", () => {
    expect(isAllowedExternalUrl("https://github.com/example/project")).toBe(true);
    for (const value of ["https://openai.com/research", "http://github.com", "https://localhost/x",
      "https://127.0.0.1/x", "https://192.168.1.1/x", "https://0.0.0.0/x",
      "https://[::ffff:127.0.0.1]/x", "file:///C:/secret", "javascript:alert(1)"]) {
      expect(isAllowedExternalUrl(value)).toBe(false);
    }
    expect(isRendererPath("/v1/conversations?limit=20")).toBe(true);
    for (const value of ["https://evil.test", "//evil.test/x", "/v1/../state/gateway.token",
      "/v1/%252e%252e/state/gateway.token", "/v1/%252e%252e%252fstate/gateway.token",
      "/v1/%252e%252e%255cstate/gateway.token", "C:\\secret"]) {
      expect(isRendererPath(value)).toBe(false);
    }
  });

  it("resolves an installed credential from userData or an explicit launcher override", () => {
    const installed = resolveGatewayTokenPath({
      explicitPath: undefined,
      userDataPath: "C:\\Users\\person\\AppData\\Roaming\\Local Intelligence"
    });
    expect(installed).toBe("C:\\Users\\person\\AppData\\Roaming\\Local Intelligence\\gateway.token");
    expect(installed).not.toContain("resources");
    expect(resolveGatewayTokenPath({
      explicitPath: "D:\\farm-state\\desktop.token",
      userDataPath: "C:\\Users\\person\\AppData\\Roaming\\Local Intelligence"
    })).toBe("D:\\farm-state\\desktop.token");
  });

  it("keeps the bearer private and exposes a closed IPC channel set", () => {
    const client = new GatewayClient({ baseUrl: "http://127.0.0.1:8077", token: "top-secret" });
    expect(JSON.stringify(client)).not.toContain("top-secret");
    expect(Object.keys(client)).not.toContain("token");
    expect(new Set(IPC_CHANNELS).size).toBe(IPC_CHANNELS.length);
    expect(IPC_CHANNELS.every((channel) => channel.startsWith("local-intelligence:"))).toBe(true);
    expect(redactGatewayError("Bearer secret-value at C:\\User Data\\Local Intelligence\\gateway.token"))
      .toBe("Bearer [redacted] at [credential path]");
    expect(redactGatewayError("failed at /mnt/e/farm state/gateway.token"))
      .toBe("failed at [credential path]");
  });

  it("disables hardware acceleration before readiness and requests one instance", () => {
    const main = readFileSync(path.resolve(__dirname, "../../src/main/main.ts"), "utf8");
    const rendererHtml = readFileSync(path.resolve(__dirname, "../../src/renderer/index.html"), "utf8");
    expect(main.indexOf("app.disableHardwareAcceleration()"))
      .toBeLessThan(main.indexOf("app.whenReady()"));
    expect(main).toContain('path.join(appDataPath, "Local Intelligence")');
    const e2eValidation = main.indexOf("const e2eConfig = resolveIsolatedE2EConfig");
    expect(e2eValidation).toBeGreaterThanOrEqual(0);
    expect(e2eValidation).toBeLessThan(main.indexOf('app.setPath("userData"'));
    expect(e2eValidation).toBeLessThan(main.indexOf("const tokenPath = resolveGatewayTokenPath"));
    expect(e2eValidation).toBeLessThan(main.indexOf("const script = resolveSupervisorScript"));
    expect(main).toContain("app.requestSingleInstanceLock()");
    expect(main).not.toContain("loadURL(");
    expect(main).toContain("loadFile(");
    expect(rendererHtml).toContain("connect-src 'none'");
    expect(rendererHtml).toContain("object-src 'none'");
  });

  it("uses the fixed disposable Windows identity only for validated packaged E2E", () => {
    const main = readFileSync(path.resolve(__dirname, "../../src/main/main.ts"), "utf8");
    const e2eValidation = main.indexOf("const e2eConfig = resolveIsolatedE2EConfig");
    const appUserModelSelection = main.indexOf("const appUserModelId = e2eConfig !== null && app.isPackaged");
    expect(appUserModelSelection).toBeGreaterThan(e2eValidation);
    expect(main).toMatch(
      /const appUserModelId = e2eConfig !== null && app\.isPackaged\r?\n\s+\? "com\.jeherizon\.localintelligence\.disposableacceptance"\r?\n\s+: "com\.jeherizon\.localintelligence";/
    );
    expect(main).toContain("app.setAppUserModelId(appUserModelId)");
    expect(main).toContain("appId: appUserModelId");
    expect(appUserModelSelection).toBeLessThan(main.indexOf("app.requestSingleInstanceLock()"));
  });
});
