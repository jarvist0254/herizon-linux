import { spawn } from "node:child_process";
import path from "node:path";

export function resolveSupervisorScript(appPath: string, resourcesPath: string, packaged: boolean): string {
  return packaged ? path.join(resourcesPath, "start_local_inference_gateway.ps1") :
    path.resolve(appPath, "..", "scripts", "start_local_inference_gateway.ps1");
}

export function supervisorLaunchSpec(scriptPath: string) {
  return {
    command: "powershell.exe",
    args: ["-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", scriptPath],
    options: { windowsHide: true, detached: true, stdio: "ignore" as const }
  };
}

export function launchGatewaySupervisor(scriptPath: string): void {
  const spec = supervisorLaunchSpec(scriptPath);
  const child = spawn(spec.command, spec.args, spec.options);
  child.unref();
}
