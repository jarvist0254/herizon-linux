"""Private manual checks. The optional full repack uses memory only."""
from contextlib import contextmanager
import gzip
import io
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import build_chat as b


class ManualTests(unittest.TestCase):
    def test_reproducible_gzip(self):
        raw = b.MAN_SOURCE.read_bytes().replace(b"\r\n", b"\n")
        gz = b.manual(raw)
        self.assertEqual(gzip.decompress(gz), raw)
        self.assertEqual(gz, b.manual(raw.replace(b"\n", b"\r\n")))
        self.assertEqual(gz[3:8], bytes(5))
        self.assertNotEqual(b.sha(gz), b.MAN_OLD_SHA)
        with self.assertRaises(ValueError):
            b.manual(raw.replace(b"rc.3", b"rc.2"))

    def test_cli_reference(self):
        text = b.MAN_SOURCE.read_text(encoding="utf8").replace(r"\-", "-")
        cli = (b.ROOT / "src/opt/herizon/li/rc_terminal.py").read_text(encoding="utf8")
        flags = set(re.findall(r"""add_argument\(['"](--[\w-]+)""", cli)) | {"--help"}
        self.assertTrue({"--voice", "--approval", "--prompt"} <= flags)
        for flag in flags:
            self.assertIn(flag, text)
        for item in ("/goals", "/goal resume ID", "/goal refine ID", "/review ID", "/confirm ID",
                     "/save ID", "/run ID [sample]", "/desktop approve CODE", "/noca test",
                     "/new", "/reset", "/diagnostics", ":record", ":picker", ":noca", "type send"):
            self.assertIn(item, text)

    def test_no_duplicate_manual(self):
        with self.assertRaisesRegex(ValueError, "docs/herizon.1"):
            b.build(None, {}, {b.MAN_PATH: b""}, False)


class MemoryDeb:
    """Minimal archive target for the real build_one writer and verifier."""
    name = f"{b.SYSTEM}_{b.NEW}_amd64.deb"

    def __init__(self):
        self.data = io.BytesIO()

    @contextmanager
    def open(self, mode):
        if mode == "xb":
            if self.data.tell():
                raise FileExistsError(self.name)
        elif mode == "rb":
            self.data.seek(0)
        else:
            raise ValueError(mode)
        yield self.data


def repack():
    src = b.ROOT.parent / "unsigned-rc3-5" / f"{b.SYSTEM}_{b.OLD}_amd64.deb"
    out = MemoryDeb()
    raw = b.MAN_SOURCE.read_bytes()
    gz = b.manual(raw)
    owned = b.build_one(src, out, {}, {b.MAN_PATH: gz}, True)
    b.require(owned == {b.MAN_PATH}, "manual ownership")
    print("Document SHA256", b.sha(raw))
    print("Gzip SHA256", b.sha(gz))


if __name__ == "__main__":
    if sys.argv[1:] == ["--repack"]:
        repack()
    else:
        unittest.main()
