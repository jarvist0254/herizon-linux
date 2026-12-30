"""Prepare, run or recover a networkless private chat ISO remaster. No signing."""
import argparse
import io
import json
import hashlib
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess as sp
import tarfile
import threading
import time

import build_chat as b

TOOLS = Path(__file__).resolve().parent
PREP = b.ROOT.parent
ISO = PREP / "bundle5/Herizon-Linux-by-JE-Horizon-1.2.4.1-rc.3-amd64.iso"
ISO_SHA = "2fb0eb234bcc9e8c10aa5921155fc09372ca95c4b815d6383d50ab87088ca7b0"
QEMU = Path("E:/red-team-ai/haven-field/vendor-staging/qemu-x86-conservative-20261009/qemu-system-x86_64.exe")
BASE = Path("S:/Herizon-review17-install-disposable.qcow2")
QA = PREP.parent / "rc2-aplus/qa"
SIZE = 9 * 2**30
NAME = "Herizon-PRIVATE-chat-1.2.4.1-rc.3-16-amd64.iso"
MARK = "PRIVATE_RC3_16_EXPORT_COMPLETE"


def payload(proof):
    ready = {}
    for line in (PREP / "master5/ready.sha256").read_text().splitlines():
        h, name = line.split("  ")
        b.require(re.fullmatch("[a-f0-9]{64}", h) and not name.startswith("/") and ".." not in name, "unsafe pin")
        ready[name] = h
    ready.update(proof["source"])
    files = {}
    for name in ("check", "install", "setup"):
        files[f"payload/{name}.sh"] = (TOOLS / f"remaster_{name}.sh").read_bytes().replace(b"\r\n", b"\n")
    for name, data in [("packages", proof["packages"]), ("ready", ready)]:
        files[f"payload/{name}.sha256"] = "".join(f"{v}  {k}\n" for k, v in sorted(data.items())).encode()
    return files


def arguments(wd):
    return [str(QEMU), "-name", "Herizon-private-rc3-chat", "-machine", "q35",
            "-accel", "whpx", "-cpu", "qemu64", "-m", "5120", "-smp", "2",
            "-nic", "none", "-display", "none", "-monitor", "none", "-serial", "stdio",
            "-no-reboot", "-kernel", str(QA / "vmlinuz"), "-initrd", str(QA / "initrd.img"),
            "-append", "root=/dev/vda2 rw console=ttyS0 init=/bin/bash loglevel=4 quiet",
            "-drive", f"file={BASE.as_posix()},format=qcow2,if=virtio,snapshot=on",
            "-drive", "file=input.tar,format=raw,if=virtio,readonly=on",
            "-drive", f"file={ISO.as_posix()},format=raw,if=virtio,readonly=on",
            "-drive", "file=output.raw,format=raw,if=virtio"]


def stage(out, proof):
    wd = out / "master"
    b.require(wd.resolve() == wd and not wd.exists(), "requires fresh master")
    b.require(ISO.stat().st_size == 6692077568 and b.digest(ISO) == ISO_SHA, "source ISO drift")
    wd.mkdir()
    with tarfile.open(wd / "input.tar", "x") as t:
        for name in sorted(proof["packages"]):
            t.add(out / name, arcname="repo/" + name, recursive=False)
        for name, data in payload(proof).items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    verify_input(wd, proof)
    manifest = dict(iso=ISO_SHA, provenance=b.digest(out / "provenance.json"),
                    remaster=b.digest(Path(__file__)), payload=b.digest(wd / "input.tar"),
                    qemu=arguments(wd), representative=proof["representative"])
    (wd / "plan.json").write_text(json.dumps(manifest, indent=2))
    print("Prepared private offline remaster", wd, flush=True)


def verify_input(wd, proof):
    expected = {f"repo/{k}": v for k, v in proof["packages"].items()}
    expected.update({k: b.sha(v) for k, v in payload(proof).items()})
    with tarfile.open(wd / "input.tar") as t:
        for member in t:
            b.require(member.isfile() and member.name in expected, member.name)
            h = hashlib.sha256()
            with t.extractfile(member) as fp:
                for chunk in iter(lambda: fp.read(4 << 20), b""):
                    h.update(chunk)
            b.require(h.hexdigest() == expected.pop(member.name), "bad input " + member.name)
    b.require(not expected and len(proof["packages"]) == 4, "incomplete payload")


def stat(path):
    s = path.stat()
    return s.st_ino, s.st_mtime_ns, s.st_size


def run(wd):
    import psutil
    b.require(shutil.disk_usage(wd).free > 50 * 2**30, "need room for temporary snapshot, raw export and ISO")
    b.require(psutil.virtual_memory().available > 8 * 2**30, "not enough free RAM")
    b.require(wd.resolve() == wd and wd.is_dir(), "unexpected master")
    before = [stat(x) for x in (BASE, ISO)]
    temp = wd / "tmp"
    temp.mkdir()
    env = dict(os.environ, TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp))
    with (wd / "output.raw").open("xb") as f:
        f.truncate(SIZE)
    with (wd / "serial.log").open("xb", buffering=0) as log:
        p = sp.Popen(arguments(wd), cwd=wd, env=env, stdin=sp.PIPE, stdout=sp.PIPE,
                     stderr=sp.STDOUT, creationflags=sp.CREATE_NO_WINDOW)
        q = queue.Queue()

        def read():
            while chunk := p.stdout.read1(8192):
                q.put(chunk)
            q.put(None)

        threading.Thread(target=read, daemon=True).start()
        start = time.monotonic()
        sent, buf = False, b""
        try:
            while True:
                remain = (5400 if sent else 300) - (time.monotonic() - start)
                b.require(remain > 0, "VM timeout")
                data = q.get(timeout=remain)
                if data is None:
                    break
                log.write(data)
                buf = (buf + data)[-8192:]
                if not sent and b":/# " in buf:
                    sent = True
                    cmd = b"tar xf /dev/vdb && bash /payload/setup.sh || { echo PRIVATE_BUILD_ERROR; sync; poweroff -f; }\n"
                    for c in cmd:
                        p.stdin.write(bytes([c]))
                        p.stdin.flush()
                        time.sleep(.065)
                if sent:
                    print(data.decode(errors="replace"), end="", flush=True)
            b.require(p.wait(timeout=30) == 0 and MARK.encode() in buf, "VM did not export")
        finally:
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=30)
            b.require(before == [stat(x) for x in (BASE, ISO)], "input modified")


def extract(wd):
    log = (wd / "serial.log").read_text(errors="replace")
    b.require(log.count(MARK) == 1 and "EFI_FALLBACK_INPUTS_OK" in log, "no verified export")
    size = int(re.findall(r"ISO_SIZE=(\d+)", log)[-1])
    expected = re.findall(r"([0-9a-f]{64})  /new\.iso", log)[-1]
    b.require(6_000_000_000 < size < SIZE and size % 2048 == 0, "unexpected ISO size")
    target = wd.parent / NAME
    partial = wd / "private.iso.partial"
    b.require(not target.exists(), "ISO already exists")
    with (wd / "output.raw").open("rb") as src, partial.open("xb") as dst:
        left = size
        while left:
            chunk = src.read(min(8 << 20, left))
            b.require(chunk, "short export")
            dst.write(chunk)
            left -= len(chunk)
    b.require(b.digest(partial) == expected, "ISO digest mismatch")
    partial.rename(target)
    (target.parent / "SHA256SUMS").write_bytes(f"{expected}  {NAME}\n".encode())
    receipt = dict(output=NAME, size=size, sha256=expected, plan=b.digest(wd / "plan.json"),
                   log=b.digest(wd / "serial.log"), provenance=b.digest(wd.parent / "provenance.json"))
    (wd.parent / "iso-proof.json").write_text(json.dumps(receipt, indent=2))
    print("Verified private export", target, expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "run", "extract"])
    parser.add_argument("label")
    args = parser.parse_args()
    out = b.work(args.label)
    wd = out / "master"
    if args.action == "prepare":
        proof = b.build(out, *b.sources(), False)
        stage(out, proof)
        return
    plan = json.loads((wd / "plan.json").read_text())
    proof = json.loads((out / "provenance.json").read_text())
    b.require(wd == wd.resolve() and not plan["representative"] and not proof["representative"], "not a candidate")
    b.require(plan["provenance"] == b.digest(out / "provenance.json") and plan["iso"] == ISO_SHA, "plan drift")
    if args.action == "run":
        b.require(plan["remaster"] == b.digest(Path(__file__)) and plan["qemu"] == arguments(wd), "runner drift")
        b.require(plan["payload"] == b.digest(wd / "input.tar") and b.digest(ISO) == ISO_SHA, "input drift")
        verify_input(wd, proof)
        run(wd)
    extract(wd)


if __name__ == "__main__":
    main()
