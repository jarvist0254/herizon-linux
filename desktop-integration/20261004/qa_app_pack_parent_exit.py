import json
import os
import subprocess
import sys
import time
from pathlib import Path

catalog = json.load(open("/opt/herizon/app-packs/catalog.json", encoding="utf-8"))
packages = [row["name"] for row in catalog["entries"] if row["pack"] == "games"]
log = Path("/var/log/herizon/app-packs/games.log")
def service_links():
    result = subprocess.run(["bash", "-lc", "find /etc/systemd/system -path '*wants/*' -type l -printf '%p -> %l\\n'"], capture_output=True, text=True)
    return set(result.stdout.splitlines())
before = service_links()
command = [sys.executable, "-m", "li.app_pack_task", "games"]
caller_code = "import subprocess,sys; p=subprocess.run(" + repr(command) + ",stdout=subprocess.PIPE,stderr=subprocess.PIPE); sys.exit(p.returncode)"
caller = subprocess.Popen([sys.executable, "-c", caller_code], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
deadline = time.monotonic() + 45
while time.monotonic() < deadline:
    if log.exists() and "Unpacking" in log.read_text(errors="replace"):
        break
    if caller.poll() is not None:
        raise RuntimeError("capturing GUI-caller exited before package work began")
    time.sleep(0.2)
else:
    raise TimeoutError("installer did not begin within 45 seconds")
caller.kill()
caller.wait(timeout=5)
deadline = time.monotonic() + 180
installed = []
while time.monotonic() < deadline:
    result = subprocess.run(["dpkg-query", "-W", "-f=${binary:Package}\t${db:Status-Abbrev}\\n", *packages], capture_output=True, text=True)
    installed = [line for line in result.stdout.splitlines() if "\tii " in line]
    tail = log.read_text(errors="replace")[-4096:] if log.exists() else ""
    if len(installed) == len(packages) and "Processing triggers for" in tail:
        break
    time.sleep(1)
after = service_links()
print(json.dumps({
    "caller_exit": caller.returncode,
    "caller_terminated_while_installing": caller.returncode is not None and caller.returncode < 0,
    "direct_packages_installed": len(installed),
    "direct_packages_expected": len(packages),
    "new_service_enable_links": sorted(after - before),
    "log_exists": log.exists(),
    "log_bytes": log.stat().st_size if log.exists() else 0,
    "log_has_completion": "Processing triggers for" in tail,
    "log_tail": tail.splitlines()[-8:],
}, indent=2))
assert len(installed) == len(packages)
assert "Processing triggers for" in tail
