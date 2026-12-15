import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "assemble_release.py"
SPEC = importlib.util.spec_from_file_location("assemble_release", SCRIPT)
assert SPEC and SPEC.loader
assemble_release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(assemble_release)


class ReleaseAssemblyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.parts = self.root / "parts"
        self.parts.mkdir()
        self.output = self.root / "herizon-test.iso"
        self.part_bytes = [b"first-part\x00", b"second-part-data"]
        part_records = []
        for index, payload in enumerate(self.part_bytes, 1):
            name = f"herizon-test.iso.part-{index:04d}-of-0002"
            (self.parts / name).write_bytes(payload)
            part_records.append({
                "index": index,
                "filename": name,
                "size": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            })
        whole = b"".join(self.part_bytes)
        self.manifest = self.root / "herizon-test.parts.json"
        self.data = {
            "format": "herizon-release-parts/v1",
            "release": "test",
            "artifact": self.output.name,
            "part_count": len(part_records),
            "total_size": len(whole),
            "sha256": hashlib.sha256(whole).hexdigest(),
            "parts": part_records,
        }
        self.write_manifest()

    def tearDown(self):
        self.temp.cleanup()

    def write_manifest(self):
        self.manifest.write_text(json.dumps(self.data), encoding="utf-8")

    def test_valid_parts_assemble_and_match_full_hash(self):
        size, digest = assemble_release.assemble(self.manifest, self.parts, self.output)
        expected = b"".join(self.part_bytes)
        self.assertEqual(self.output.read_bytes(), expected)
        self.assertEqual(size, len(expected))
        self.assertEqual(digest, hashlib.sha256(expected).hexdigest())

    def test_refuses_part_path_traversal(self):
        self.data["parts"][0]["filename"] = "..\\outside.part"
        self.write_manifest()
        with self.assertRaisesRegex(assemble_release.AssemblyError, "plain filename"):
            assemble_release.assemble(self.manifest, self.parts, self.output)

    def test_rejects_changed_part_hash_without_output(self):
        (self.parts / self.data["parts"][0]["filename"]).write_bytes(b"tampered")
        with self.assertRaisesRegex(assemble_release.AssemblyError, "size mismatch|SHA-256 mismatch"):
            assemble_release.assemble(self.manifest, self.parts, self.output)
        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.root.glob("*.partial")), [])

    def test_refuses_to_overwrite_existing_output(self):
        self.output.write_bytes(b"keep-me")
        with self.assertRaisesRegex(assemble_release.AssemblyError, "overwrite"):
            assemble_release.assemble(self.manifest, self.parts, self.output)
        self.assertEqual(self.output.read_bytes(), b"keep-me")

    def test_rejects_noncontiguous_indexes(self):
        self.data["parts"][1]["index"] = 3
        self.write_manifest()
        with self.assertRaisesRegex(assemble_release.AssemblyError, "contiguous"):
            assemble_release.assemble(self.manifest, self.parts, self.output)

    def test_full_iso_hash_mismatch_leaves_no_output(self):
        self.data["sha256"] = "0" * 64
        self.write_manifest()
        with self.assertRaisesRegex(assemble_release.AssemblyError, "ISO SHA-256"):
            assemble_release.assemble(self.manifest, self.parts, self.output)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
