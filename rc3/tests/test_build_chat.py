import io
from pathlib import Path
import sys
import tarfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import build_chat as b


def fixture():
    base, _ = b.sources()
    src = {}
    with tarfile.open(fileobj=io.BytesIO(b.git("archive", b.BASE, "src"))) as t:
        for item in t:
            if item.isfile():
                src[item.name[4:]] = t.extractfile(item).read()
    assert {k: b.blob(v) for k, v in src.items()} == base
    src["opt/herizon/li/rc_terminal.py"] += b"\n# private packaging probe\n"
    src["opt/herizon/li/build_probe/new_module.py"] = b"VALUE = 42\n"
    return base, src


class PackagingTests(unittest.TestCase):
    def test_invalid_source(self):
        with self.assertRaises(SyntaxError):
            b.delta({}, {"opt/herizon/li/test.py": b"def ("})

    def test_output_escape(self):
        for name in ["build-../target", "../build-bad", "build-x/y", "release"]:
            with self.assertRaises(ValueError):
                b.work(name)

    def test_unowned(self):
        with self.assertRaises(ValueError):
            b.delta({}, {"etc/passwd": b"change"})


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1].startswith("build-probe"):
        out = b.work(sys.argv[1])
        base, src = fixture()
        b.build(out, base, src, True, representative=True)
        b.build(out, base, src, False, representative=True)
    else:
        unittest.main()
