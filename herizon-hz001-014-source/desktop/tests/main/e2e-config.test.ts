import path from "node:path";
import { describe, expect, it } from "vitest";
import { resolveIsolatedE2EConfig } from "../../src/main/e2e-config";

const appData = path.resolve("C:\\Users\\e2e\\AppData\\Roaming");
const isolatedUserData = path.resolve("C:\\e2e-fixtures\\Local Intelligence");
const productionUserData = path.resolve(appData, "Local Intelligence");

function env(overrides: NodeJS.ProcessEnv = {}): NodeJS.ProcessEnv {
  return {
    LOCAL_INTELLIGENCE_E2E: "1",
    LOCAL_INTELLIGENCE_E2E_PORT: "49152",
    LOCAL_INTELLIGENCE_E2E_TOKEN: "isolated-test-token",
    LOCAL_INTELLIGENCE_E2E_USER_DATA: isolatedUserData,
    ...overrides
  };
}

describe("isolated Electron E2E configuration", () => {
  it("admits only complete isolated configuration and requires the packaged sentinel", () => {
    expect(resolveIsolatedE2EConfig({ isPackaged: false, appDataPath: appData, env: env() }))
      .toMatchObject({ port: 49152, token: "isolated-test-token", userData: isolatedUserData });
    expect(() => resolveIsolatedE2EConfig({ isPackaged: true, appDataPath: appData, env: env() }))
      .toThrow("Isolated E2E configuration unavailable");
    expect(resolveIsolatedE2EConfig({ isPackaged: true, appDataPath: appData, env: env({ LOCAL_INTELLIGENCE_E2E_PACKAGED_READY: "1" }) }))
      .toMatchObject({ port: 49152, userData: isolatedUserData });
  });

  it.each([
    [{ LOCAL_INTELLIGENCE_E2E_PORT: undefined }],
    [{ LOCAL_INTELLIGENCE_E2E_TOKEN: undefined }],
    [{ LOCAL_INTELLIGENCE_E2E_USER_DATA: undefined }],
    [{ LOCAL_INTELLIGENCE_E2E_PORT: "0" }],
    [{ LOCAL_INTELLIGENCE_E2E_PORT: "8077" }],
    [{ LOCAL_INTELLIGENCE_E2E_PORT: "99999" }],
    [{ LOCAL_INTELLIGENCE_E2E_PORT: "49152.5" }],
    [{ LOCAL_INTELLIGENCE_E2E_PORT: "not-a-port" }],
    [{ LOCAL_INTELLIGENCE_E2E_TOKEN: "   " }],
    [{ LOCAL_INTELLIGENCE_E2E_TOKEN: " isolated-test-token " }],
    [{ LOCAL_INTELLIGENCE_E2E_USER_DATA: productionUserData }],
    [{ LOCAL_INTELLIGENCE_E2E_USER_DATA: path.join(appData, "nested", "..", "Local Intelligence") }]
  ])("rejects unsafe or incomplete E2E input: %j", (overrides) => {
    expect(() => resolveIsolatedE2EConfig({ isPackaged: false, appDataPath: appData, env: env(overrides) }))
      .toThrow("Isolated E2E configuration unavailable");
  });

  it("keeps ordinary launches out of the isolated path", () => {
    expect(resolveIsolatedE2EConfig({ isPackaged: true, appDataPath: appData, env: {} })).toBeNull();
  });
});
