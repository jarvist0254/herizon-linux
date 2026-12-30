"""Offline safety checks, including the real public ISO when invoked with a probe label."""
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import remaster_chat as r


class RemasterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (r.b.ROOT / "work").mkdir(exist_ok=True)

    def test_qemu_devices(self):
        args = r.arguments(r.b.work("build-probe"))
        self.assertEqual(args[args.index("-nic") + 1], "none")
        drives = [args[i+1] for i, arg in enumerate(args) if arg == "-drive"]
        self.assertEqual(len(drives), 4)
        self.assertIn("snapshot=on", drives[0])
        self.assertIn("readonly=on", drives[1])
        self.assertIn("readonly=on", drives[2])
        self.assertIn(r.ISO.as_posix(), drives[2])
        self.assertEqual(drives[3], "file=output.raw,format=raw,if=virtio")

    def test_shell(self):
        bash = Path("C:/Program Files/Git/bin/bash.exe")
        self.assertTrue(bash.is_file(), "requires Git Bash, never the Windows WSL launcher")
        for name, script in r.payload({"packages": {}, "source": {}}).items():
            if name.endswith(".sh"):
                subprocess.run([bash, "--noprofile", "--norc", "-n"], input=script, check=True)
                self.assertNotIn(b"apt-get update", script)
                self.assertNotIn(b"--allow-unauthenticated", script)

    def test_unexpected_payload(self):
        with tempfile.TemporaryDirectory(prefix="build-test-", dir=r.b.ROOT / "work") as d:
            wd = Path(d)
            with tarfile.open(wd / "input.tar", "x") as t:
                t.addfile(tarfile.TarInfo("unexpected"))
            with self.assertRaisesRegex(ValueError, "unexpected"):
                r.verify_input(wd, {"source": {}, "packages": {}})

    def test_no_false_export(self):
        with tempfile.TemporaryDirectory(prefix="build-test-", dir=r.b.ROOT / "work") as d:
            wd = Path(d)
            (wd / "serial.log").write_text("failed")
            with self.assertRaisesRegex(ValueError, "no verified export"):
                r.extract(wd)


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1].startswith("build-probe"):
        out = r.b.work(sys.argv[1])
        proof = json.loads((out / "provenance.json").read_text())
        r.b.require(proof["representative"], "expected representative package set")
        if not (out / "master").exists():
            r.stage(out, proof)
        r.verify_input(out / "master", proof)
        print("Verified private input. No VM launched.")
    else:
        unittest.main()
