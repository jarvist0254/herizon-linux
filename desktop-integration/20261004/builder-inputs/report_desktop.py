import json
import pathlib
import subprocess
import tempfile

catalog_path = pathlib.Path("/opt/herizon/app-packs/catalog.json")
data = json.loads(catalog_path.read_text(encoding="utf-8"))
core = [entry["name"] for entry in data["entries"] if entry["pack"] == "core"]
missing = []
for name in core:
    result = subprocess.run(
        ["dpkg-query", "-W", "-f=${db:Status-Status}", name],
        text=True, capture_output=True,
    )
    if result.returncode or result.stdout.strip() != "installed":
        missing.append(name)
if missing:
    raise SystemExit("core catalog packages not installed: " + ", ".join(missing))
print(f"Core catalog direct packages installed: {len(core)}/30")

cache = pathlib.Path("/var/cache/herizon/app-packs")
total_bytes = 0
archive_count = 0
unit_packages = set()
enable_script_packages = set()
for pack in data["packs"]:
    if pack == "core":
        continue
    archives = sorted((cache / pack).glob("*.deb"))
    pack_bytes = sum(item.stat().st_size for item in archives)
    archive_count += len(archives)
    total_bytes += pack_bytes
    print(f"Pack {pack}: {len(archives)} archives, {pack_bytes} bytes")
    for archive in archives:
        package = subprocess.check_output(
            ["dpkg-deb", "-f", str(archive), "Package"], text=True
        ).strip()
        contents = subprocess.check_output(
            ["dpkg-deb", "--contents", str(archive)], text=True, errors="replace"
        )
        if any("systemd/system/" in line and any(
                line.split()[-1].endswith(suffix)
                for suffix in (".service", ".timer", ".socket", ".target"))
               for line in contents.splitlines()):
            unit_packages.add(package)
            with tempfile.TemporaryDirectory(prefix="herizon-pack-control-") as temp:
                subprocess.run(["dpkg-deb", "--control", str(archive), temp], check=True)
                postinst = pathlib.Path(temp, "postinst")
                if postinst.exists():
                    text = postinst.read_text(encoding="utf-8", errors="replace")
                    if "deb-systemd-helper enable" in text or "systemctl enable" in text:
                        enable_script_packages.add(package)

print(f"Optional pack cache: {archive_count} archives, {total_bytes} bytes")
lists_root = pathlib.Path("/var/lib/apt/lists")
list_bytes = sum(path.stat().st_size for path in lists_root.rglob("*") if path.is_file())
print(f"Retained APT lists: {list_bytes} bytes")
print("Cached packages carrying systemd units: " + (", ".join(sorted(unit_packages)) or "none"))
print("Cached unit packages whose postinst enables units: " +
      (", ".join(sorted(enable_script_packages)) or "none"))

wanted = pathlib.Path("/etc/systemd/system")
enabled_links = sorted(
    str(path.relative_to(wanted)) for path in wanted.rglob("*")
    if path.is_symlink() and ".wants" in path.parts
)
print("Systemd enabled links: " + (", ".join(enabled_links) or "none found"))
display_manager = wanted / "display-manager.service"
if display_manager.is_symlink():
    print(f"Display manager unit alias: {display_manager.readlink()}")

runtime = pathlib.Path("/opt/herizon/llama")
print(f"Generic x64 backend present: {(runtime / 'libggml-cpu-x64.so').is_file()}")
print("CPU flags reported to builder:")
try:
    cpuinfo = pathlib.Path("/proc/cpuinfo").read_text(errors="replace")
    flags = next((line.split(":", 1)[1].strip() for line in cpuinfo.splitlines()
                  if line.startswith("flags\t") or line.startswith("flags :")), "unavailable")
    print(flags)
except OSError as exc:
    print(f"unavailable: {exc}")

summary = {
    "catalog_direct_core_packages": len(core),
    "offline_archive_count": archive_count,
    "offline_archive_bytes": total_bytes,
    "apt_list_bytes": list_bytes,
    "cached_service_unit_packages": sorted(unit_packages),
    "cached_postinst_enable_packages": sorted(enable_script_packages),
    "enabled_systemd_links": enabled_links,
    "llama_cpu_x64_backend_present": (runtime / "libggml-cpu-x64.so").is_file(),
}
pathlib.Path("/opt/herizon/desktop-builder-report.json").write_text(
    json.dumps(summary, indent=2) + "\n", encoding="utf-8"
)
