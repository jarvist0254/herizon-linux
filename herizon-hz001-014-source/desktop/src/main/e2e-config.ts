import path from "node:path";

export interface IsolatedE2EConfig {
  port: number;
  token: string;
  userData: string;
}

export interface IsolatedE2EOptions {
  appDataPath: string;
  env: NodeJS.ProcessEnv;
  isPackaged: boolean;
}

const unavailable = () => { throw new Error("Isolated E2E configuration unavailable"); };
const sameWindowsPath = (left: string, right: string) =>
  path.normalize(left).toLocaleLowerCase() === path.normalize(right).toLocaleLowerCase();

/**
 * Validates the opt-in test transport before Electron can select a profile or credential path.
 * A requested but incomplete test mode is refused rather than falling through to normal state.
 */
export function resolveIsolatedE2EConfig({ appDataPath, env, isPackaged }: IsolatedE2EOptions): IsolatedE2EConfig | null {
  if (env.LOCAL_INTELLIGENCE_E2E !== "1") return null;
  if (isPackaged && env.LOCAL_INTELLIGENCE_E2E_PACKAGED_READY !== "1") return unavailable();
  const rawUserData = env.LOCAL_INTELLIGENCE_E2E_USER_DATA;
  const rawPort = env.LOCAL_INTELLIGENCE_E2E_PORT;
  const token = env.LOCAL_INTELLIGENCE_E2E_TOKEN;
  if (typeof rawUserData !== "string" || !rawUserData || rawUserData !== rawUserData.trim() ||
      typeof rawPort !== "string" || !/^[1-9]\d{0,4}$/.test(rawPort) ||
      typeof token !== "string" || !token || token !== token.trim()) return unavailable();
  const port = Number(rawPort);
  if (!Number.isInteger(port) || port > 65_535 || port === 8077) return unavailable();
  const userData = path.resolve(rawUserData);
  const productionUserData = path.resolve(appDataPath, "Local Intelligence");
  if (sameWindowsPath(userData, productionUserData)) return unavailable();
  return { port, token, userData };
}
