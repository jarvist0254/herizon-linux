import type { BrowserWindowConstructorOptions } from "electron";
import path from "node:path";

const APPROVED_EXTERNAL_ORIGINS = new Set([
  "https://github.com",
  "https://docs.python.org",
  "https://learn.microsoft.com"
]);

export function browserWindowOptions(preload: string): BrowserWindowConstructorOptions {
  return {
    width: 1280,
    height: 820,
    minWidth: 960,
    minHeight: 660,
    show: false,
    backgroundColor: "#0B0F14",
    autoHideMenuBar: false,
    webPreferences: {
      preload,
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      webSecurity: true,
      allowRunningInsecureContent: false,
      spellcheck: true
    }
  };
}

export function isAllowedExternalUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return url.protocol === "https:" && !url.username && !url.password
      && APPROVED_EXTERNAL_ORIGINS.has(url.origin);
  } catch {
    return false;
  }
}

export function resolveGatewayTokenPath(options: {
  explicitPath: string | undefined;
  userDataPath: string;
}): string {
  const explicit = options.explicitPath?.trim();
  return explicit || path.join(options.userDataPath, "gateway.token");
}

function fullyDecodeSegment(value: string): string {
  let current = value;
  for (let pass = 0; pass < 4; pass += 1) {
    const decoded = decodeURIComponent(current);
    if (decoded === current) return decoded;
    current = decoded;
  }
  if (decodeURIComponent(current) !== current) throw new URIError("excessive path encoding");
  return current;
}

export function isRendererPath(value: string): boolean {
  if (typeof value !== "string" || !value.startsWith("/") || value.startsWith("//") || value.includes("\\")) {
    return false;
  }
  try {
    const rawPath = value.split(/[?#]/, 1)[0];
    const rawSegments = rawPath.split("/");
    for (const segment of rawSegments) {
      const decodedSegment = fullyDecodeSegment(segment);
      if (decodedSegment === "." || decodedSegment === ".."
          || decodedSegment.includes("/") || decodedSegment.includes("\\")) return false;
    }
    const url = new URL(value, "https://renderer.invalid");
    if (url.origin !== "https://renderer.invalid" || url.hash) return false;
    const decoded = decodeURIComponent(url.pathname);
    if (decoded.split("/").some((part) => part === "." || part === "..")) return false;
    for (const key of url.searchParams.keys()) {
      if (["token", "authorization", "bearer"].includes(key.toLowerCase())) return false;
    }
    return true;
  } catch {
    return false;
  }
}
