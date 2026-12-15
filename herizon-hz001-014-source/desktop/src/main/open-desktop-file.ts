import { spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";

export function isPdfPath(filePath: string): boolean {
  return filePath.toLowerCase().endsWith(".pdf");
}

const ADOBE_RELATIVES = [
  ["Adobe", "Acrobat DC", "Acrobat", "Acrobat.exe"],
  ["Adobe", "Acrobat", "Acrobat", "Acrobat.exe"],
  ["Adobe", "Acrobat Reader DC", "Reader", "AcroRd32.exe"],
  ["Adobe", "Acrobat Reader DC", "Reader", "Acrobat.exe"],
  ["Adobe", "Acrobat Reader", "Reader", "AcroRd32.exe"]
];

export function resolveAdobeExecutable(
  exists: (candidate: string) => boolean = existsSync,
  env: NodeJS.ProcessEnv = process.env
): string | undefined {
  const roots = [
    env.ProgramFiles,
    env["ProgramFiles(x86)"],
    "C:\\Program Files",
    "C:\\Program Files (x86)"
  ].filter((value, index, all): value is string => Boolean(value) && all.indexOf(value) === index);
  for (const root of roots) {
    for (const parts of ADOBE_RELATIVES) {
      const candidate = path.join(root, ...parts);
      if (exists(candidate)) return candidate;
    }
  }
  return undefined;
}

export function launchWithApp(
  appPath: string,
  filePath: string,
  spawnImpl: typeof spawn = spawn
): ChildProcess {
  const command = `start "" "${appPath}" "${filePath}"`;
  const child = spawnImpl("cmd.exe", ["/d", "/s", "/c", command], {
    detached: true,
    stdio: "ignore",
    windowsHide: true,
    windowsVerbatimArguments: true
  });
  child.unref();
  return child;
}

export async function openDesktopDocument(options: {
  nativePath: string;
  openPath: (filePath: string) => Promise<string>;
  exists?: (candidate: string) => boolean;
  spawnImpl?: typeof spawn;
  env?: NodeJS.ProcessEnv;
}): Promise<{ ok: boolean; path: string; error?: string; app?: string }> {
  const native = options.nativePath;
  if (isPdfPath(native)) {
    const adobe = resolveAdobeExecutable(options.exists ?? existsSync, options.env ?? process.env);
    if (!adobe) {
      return {
        ok: false,
        path: native,
        error: "Adobe Acrobat/Reader was not found. The PDF was not opened with the default app."
      };
    }
    try {
      launchWithApp(adobe, native, options.spawnImpl ?? spawn);
      return { ok: true, path: native, app: "adobe" };
    } catch (error) {
      return {
        ok: false,
        path: native,
        error: error instanceof Error ? error.message : "Adobe failed to launch"
      };
    }
  }
  const error = await options.openPath(native);
  if (error) return { ok: false, path: native, error };
  return { ok: true, path: native, app: "default" };
}

