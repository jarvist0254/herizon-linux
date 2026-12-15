import path from "node:path";

export function toNativeWindowsPath(value: string): string {
  const trimmed = value.trim();
  const wsl = trimmed.match(/^\/mnt\/([a-z])\/(.*)$/i);
  if (wsl?.[1] && wsl[2] !== undefined) {
    return `${wsl[1].toUpperCase()}:\\${wsl[2].replace(/\//g, "\\")}`;
  }
  return trimmed;
}

export function isPathInsideRoot(root: string, candidate: string): boolean {
  const base = path.resolve(root);
  const target = path.resolve(candidate);
  const relative = path.relative(base, target);
  return relative !== "" && !relative.startsWith("..") && !path.isAbsolute(relative);
}
