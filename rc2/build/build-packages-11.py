"""Build RC2-11 from the authenticated RC2-9 package repository."""
from pathlib import Path
import gzip
import hashlib
import os
import shutil
import stat
import subprocess as sp

base = Path("/root/herizon-upgrade17r11")
previous = Path("/root/herizon-upgrade17r9/signed")
work = Path("/mnt/d/Herizon-RC2-20261220/review17r11")
archive_key = "21954B1E58B05EF3356A93D287BABE8C9E63828C"
old, new = "1.2.4.1~rc.2-9", "1.2.4.1~rc.2-11"
arch = {
    "herizon-runtime": "all",
    "herizon-system": "amd64",
    "herizon-development-tools": "amd64",
    "herizon-cybersecurity-tools": "amd64",
}

def run(*args, **kw):
    return sp.run(args, check=True, **kw)

def digest(path, algo="sha256"):
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, algo).hexdigest()

def verified_inputs():
    key = previous / "archive.gpg"
    fingerprints = run("gpg", "--batch", "--show-keys", "--with-colons", key,
                       capture_output=True, text=True).stdout
    assert [line.split(":")[9] for line in fingerprints.splitlines()
            if line.startswith("fpr:")] == [archive_key]
    dist = previous / "repo/dists/trixie"
    release = dist / "Release"
    assert run("gpgv", "--keyring", key, "--output", "-", dist / "InRelease",
               capture_output=True).stdout == release.read_bytes()
    run("gpgv", "--keyring", key, dist / "Release.gpg", release)
    packages = dist / "main/binary-amd64/Packages"
    lines = release.read_text().split("SHA256:\n", 1)[1].split("SHA512:\n", 1)[0]
    assert [line.split() for line in lines.splitlines() if line.endswith(" main/binary-amd64/Packages")] == [
        [digest(packages), str(packages.stat().st_size), "main/binary-amd64/Packages"]
    ]
    members = {}
    for paragraph in packages.read_text().strip().split("\n\n"):
        data = dict(x.split(": ", 1) for x in paragraph.splitlines() if ": " in x and not x[0].isspace())
        package = data["Package"]
        assert package not in members
        architecture = arch[package]
        relative = f"pool/main/h/herizon/{package}_{old}_{architecture}.deb"
        pkg = previous / "repo" / relative
        assert data["Filename"] == relative and data["Version"] == old and data["Architecture"] == architecture
        assert data["SHA256"] == digest(pkg) and data["Size"] == str(pkg.stat().st_size)
        members[package] = pkg
        print("Verified signed RC2-9 input", package, data["SHA256"], flush=True)
    assert members.keys() == arch.keys()
    return key, members

inputs = {
    "core-input": {
        'opt/herizon/li/search_ui.py',
        'opt/herizon/li/onboarding_ui.py',
        "opt/herizon/li/os_core_service.py", "opt/herizon/li/system_file_search.py",
        'opt/herizon/li/rc_artifact.py', 'opt/herizon/li/rc_intent.py', 'opt/herizon/li/rc_project.py', 'opt/herizon/li/assistance_session.py',
        "opt/herizon/li/haven_reference.py",
        "opt/herizon/li/os_assistance_client.py",
        "opt/herizon/li/os_assistance_dispatch.py",
        "opt/herizon/li/os_assistance_service.py",
        "opt/herizon/li/os_controller.py",
        "opt/herizon/li/os_local_models.py",
        "opt/herizon/li/qwen_runtime.py",
        "opt/herizon/li/rc_commands.py",
        "opt/herizon/li/rc_sessions.py",
    },
    "front-input": {
        'opt/herizon/li/rc_voice_picker.py',
        "opt/herizon/li/desktop_bubble.py",
        "opt/herizon/li/rc_terminal.py",
        "opt/herizon/li/rc_widgets.py",
        "usr/bin/herizon",
        "usr/local/bin/herizon",
        "usr/share/man/man1/herizon.1.gz",
    },
    "voice-input": {"opt/herizon/li/rc_voice.py"},
    "noca-input": {"opt/herizon/li/rc_noca.py"},
}
classification = {f"{label}/{path}": path for label, paths in inputs.items() for path in paths}
existing = set(classification.values())

def read_inputs():
    frozen = work / "assistant-ready-11.sha256"
    approved = frozen.read_text(encoding="utf-8").splitlines()
    assert len(approved) == len(classification)
    result = {}
    for line in approved:
        pin, name = line.split("  ", 1)
        rel = classification[name]
        p = work / name
        assert p.is_file() and all(not q.is_symlink() for q in (p, *p.parents) if q.is_relative_to(work))
        data = p.read_bytes()
        assert hashlib.sha256(data).hexdigest() == pin and rel not in result, name
        if rel.endswith(".py"):
            compile(data, rel, "exec")
        elif rel.endswith(".gz"):
            assert data[4:8] == b"\x00" * 4 and any(line.startswith(b".TH ") for line in gzip.decompress(data).splitlines()), name
        else:
            assert data.startswith(b"#!") and b"\r" not in data.splitlines(keepends=True)[0], name
        result[rel] = data
    return result

def patch(stage, package, payload):
    if package not in {"herizon-runtime", "herizon-system"}:
        return
    metadata = stage / "DEBIAN/md5sums"
    sums = {rel: check for check, rel in (line.split("  ", 1) for line in metadata.read_text().splitlines())}
    for rel, data in payload.items():
        runtime = rel.startswith("opt/herizon/li/")
        if runtime != (package == "herizon-runtime"):
            continue
        target = stage / rel
        mode = 0o755 if rel in {"usr/bin/herizon", "usr/local/bin/herizon"} else 0o644
        assert not any(p.is_symlink() for p in (target, *target.parents) if p.is_relative_to(stage))
        if rel in existing:
            assert target.is_file() and digest(target, "md5") == sums[rel], rel
            assert stat.S_IMODE(target.stat().st_mode) == mode
            assert (target.stat().st_uid, target.stat().st_gid) == (0, 0)
        else:
            assert not target.exists() and rel not in sums
            target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(mode)
        sums[rel] = digest(target, "md5")
        print(package, rel, digest(target), flush=True)
    metadata.write_text("".join(f"{check}  {rel}\n" for rel, check in sorted(sums.items())))

def main():
    payload = read_inputs()
    key, members = verified_inputs()
    signed = base / "signed"
    pool = signed / "repo/pool/main/h/herizon"
    pool.mkdir(parents=True)
    for package, architecture in arch.items():
        stage = base / "package-tree"
        if stage.exists():
            raise FileExistsError(stage)
        run("dpkg-deb", "-R", members[package], stage)
        control = stage / "DEBIAN/control"
        value = control.read_text()
        assert value.count(f"\nVersion: {old}\n") == 1
        value = value.replace(f"\nVersion: {old}\n", f"\nVersion: {new}\n")
        if package == "herizon-system":
            for dependency in arch.keys() - {package}:
                pin = f"{dependency} (= {old})"
                assert value.count(pin) == 1
                value = value.replace(pin, f"{dependency} (= {new})")
        patch(stage, package, payload)
        control.write_text(value)
        output = pool / f"{package}_{new}_{architecture}.deb"
        run("dpkg-deb", "-Zzstd", "-z3", "--threads-max=2", "--build", stage, output)
        shutil.rmtree(stage)
        print("Built", output.name, digest(output), flush=True)
    shutil.copyfile(key, signed / "archive.gpg")

if __name__ == "__main__":
    main()

