import hashlib
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path


MODULE = Path(__file__).resolve().parents[1] / "os_image" / "installed" / "package_provenance.py"
SPEC = importlib.util.spec_from_file_location("package_provenance", MODULE)
assert SPEC and SPEC.loader
package_provenance = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(package_provenance)


class PackageProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.copyright = self.root / "usr" / "share" / "doc" / "nmap" / "copyright"
        self.copyright.parent.mkdir(parents=True)
        self.copyright.write_text(
            "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n"
            "Source: https://example.invalid/nmap\n\n"
            "Files: *\nCopyright: Example Authors\nLicense: GPL-2+\n continuation text\n\n"
            "Files: debian/*\nCopyright: Debian Maintainers\nLicense: GPL-2+\n\n"
            "Files: helper/*\nCopyright: Other Authors\nLicense: MIT\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_installed_row_records_exact_source_identity_and_status(self):
        rows = package_provenance.parse_package_rows(
            "nmap:amd64\t7.98+dfsg-1\tnmap\t7.98+dfsg-1\tamd64\tii ",
            origin="installed-dpkg-query",
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["binary_package"], "nmap:amd64")
        self.assertEqual(rows[0]["source_package"], "nmap")
        self.assertEqual(rows[0]["source_version"], "7.98+dfsg-1")

    def test_binary_source_fallback_and_cached_origin(self):
        rows = package_provenance.parse_package_rows(
            "libexample1\t1.2-3\t\t\tamd64",
            origin="cached-deb",
        )
        self.assertEqual(rows[0]["source_package"], "libexample1")
        self.assertEqual(rows[0]["source_version"], "1.2-3")
        self.assertEqual(rows[0]["source_version_basis"], "binary-version-fallback")
        self.assertEqual(rows[0]["dpkg_status"], "cached-deb")

    def test_debian_source_field_preserves_source_version_for_binnmu(self):
        rows = package_provenance.parse_package_rows(
            "example\t1.2-3+b1\texample-source (1.2-3)\t\tamd64",
            origin="cached-deb",
        )
        self.assertEqual(rows[0]["source_package"], "example-source")
        self.assertEqual(rows[0]["source_version"], "1.2-3")
        self.assertEqual(rows[0]["source_version_basis"], "source-field-version")
        with self.assertRaises(package_provenance.ProvenanceError):
            package_provenance.parse_package_rows(
                "example\t1.2-3+b1\texample-source (1.2-3)\t1.2-3+b1\tamd64",
                origin="cached-deb",
            )

    def test_cached_rows_preserve_pack_identity_for_repeated_archives(self):
        digest = "a" * 64
        text = (
            f"nmap\t7.98+dfsg-1~bpo13+1\tnmap\t7.98+dfsg-1~bpo13+1\tamd64\t"
            f"system\tnmap_7.98+dfsg-1~bpo13+1_amd64.deb\t{digest}\n"
            f"nmap\t7.98+dfsg-1~bpo13+1\tnmap\t7.98+dfsg-1~bpo13+1\tamd64\t"
            f"cybersecurity\tnmap_7.98+dfsg-1~bpo13+1_amd64.deb\t{digest}"
        )
        rows = package_provenance.parse_package_rows(text, origin="cached-deb")
        self.assertEqual([row["cache_pack"] for row in rows], ["system", "cybersecurity"])
        self.assertEqual([row["archive_sha256"] for row in rows], [digest, digest])

    def test_cached_copyright_path_uses_validated_binary_version(self):
        row = {
            "origin": "cached-deb",
            "binary_package": "nmap",
            "binary_version": "7.98+dfsg-1~bpo13+1",
            "source_package": "nmap",
            "source_version": "7.98+dfsg-1~bpo13+1",
            "architecture": "amd64",
            "dpkg_status": "cached-deb",
            "cache_pack": "system",
            "archive_filename": "nmap_7.98+dfsg-1~bpo13+1_amd64.deb",
            "archive_sha256": "a" * 64,
        }
        target = self.root / "cached" / "nmap" / row["binary_version"] / "usr" / "share" / "doc" / "nmap" / "copyright"
        target.parent.mkdir(parents=True)
        target.write_text("License: GPL-2+\n", encoding="utf-8")
        info = package_provenance.copyright_record(row, self.root)
        self.assertEqual(info["copyright_status"], "READ")
        self.assertEqual(info["license_declarations_raw"], ["GPL-2+"])
        self.assertTrue(info["copyright_path"].startswith("/cached/nmap/7.98+dfsg-1~bpo13+1/"))

    def test_cached_copyright_prefers_archive_hash_to_avoid_version_collisions(self):
        digest = "b" * 64
        row = {
            "origin": "cached-deb",
            "binary_package": "nmap",
            "binary_version": "7.98+dfsg-1~bpo13+1",
            "source_package": "nmap",
            "source_version": "7.98+dfsg-1~bpo13+1",
            "architecture": "amd64",
            "dpkg_status": "cached-deb",
            "cache_pack": "system",
            "archive_filename": "nmap_7.98+dfsg-1~bpo13+1_amd64.deb",
            "archive_sha256": digest,
        }
        target = self.root / "cached-by-sha256" / digest / "usr" / "share" / "doc" / "nmap" / "copyright"
        target.parent.mkdir(parents=True)
        target.write_text("License: MIT\n", encoding="utf-8")
        info = package_provenance.copyright_record(row, self.root)
        self.assertEqual(info["copyright_status"], "READ")
        self.assertEqual(info["license_declarations_raw"], ["MIT"])
        self.assertTrue(info["copyright_path"].startswith(f"/cached-by-sha256/{digest}/"))

    def test_cached_archive_metadata_rejects_unsafe_version_filename_and_hash(self):
        valid_prefix = "example\t1.2-3\tsource\t1.2-3\tamd64\tsystem\t"
        with self.assertRaises(package_provenance.ProvenanceError):
            package_provenance.parse_package_rows(
                "example\t../escape\tsource\t1\tamd64", origin="cached-deb"
            )
        for suffix in ("../evil.deb\t" + "a" * 64, "x.deb\tbad"):
            with self.subTest(suffix=suffix), self.assertRaises(package_provenance.ProvenanceError):
                package_provenance.parse_package_rows(
                    valid_prefix + suffix, origin="cached-deb"
                )

    def test_uninstalled_query_status_is_skipped(self):
        rows = package_provenance.parse_package_rows(
            "sample\t1.0\tsample-src\t1.0\tall\trc ",
            origin="installed-dpkg-query",
        )
        self.assertEqual(rows, [])

    def test_dep5_license_fields_are_preserved_without_spdx_guessing(self):
        text = self.copyright.read_text(encoding="utf-8")
        values = package_provenance.parse_dep5_license_fields(text)
        self.assertEqual(values, ["GPL-2+", "MIT"])

    def test_copyright_record_hashes_file_and_keeps_source_not_checked(self):
        row = {
            "origin": "installed-dpkg-query",
            "binary_package": "nmap:amd64",
            "binary_version": "7.98+dfsg-1",
            "source_package": "nmap",
            "source_version": "7.98+dfsg-1",
            "architecture": "amd64",
            "dpkg_status": "ii ",
        }
        info = package_provenance.copyright_record(row, self.root)
        payload = self.copyright.read_bytes()
        self.assertEqual(info["copyright_status"], "READ")
        self.assertEqual(info["copyright_sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(info["license_declarations_raw"], ["GPL-2+", "MIT"])
        self.assertEqual(info["source_archive_status"], "NOT_CHECKED")

    def test_source_reference_is_package_version_specific_and_explicitly_unverified(self):
        rows = package_provenance.parse_package_rows(
            "nmap\t7.98+dfsg-1~bpo13+1\tnmap (7.98+dfsg-1~bpo13+1)\t\tamd64\tcybersecurity\t"
            "nmap_7.98+dfsg-1~bpo13+1_amd64.deb\t" + "a" * 64,
            origin="cached-deb",
        )

        info = package_provenance.copyright_record(rows[0], self.root)

        self.assertEqual(
            info["source_reference_url"],
            "https://sources.debian.org/src/nmap/7.98+dfsg-1~bpo13+1/",
        )
        self.assertEqual(info["source_reference_status"], "NOT_CHECKED")
        self.assertEqual(info["source_archive_status"], "NOT_CHECKED")

    def test_copyright_symlink_escape_is_rejected(self):
        link = self.root / "usr" / "share" / "doc" / "nmap" / "copyright"
        outside = self.root.parent / "outside-copyright-test"
        outside.write_text("License: proprietary\n", encoding="utf-8")
        link.unlink()
        try:
            link.symlink_to(Path(os.path.relpath(outside, start=link.parent)))
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is unavailable in this Windows environment")
        try:
            self.assertFalse(link.resolve().is_relative_to(self.root.resolve()))
            info = package_provenance.copyright_record(
                {"origin": "installed-dpkg-query", "binary_package": "nmap", "binary_version": "7.98+dfsg-1", "source_package": "nmap", "source_version": "7.98+dfsg-1", "architecture": "amd64", "dpkg_status": "ii "},
                self.root,
            )
            self.assertEqual(info["copyright_status"], "PATH_REJECTED")
        finally:
            outside.unlink(missing_ok=True)

    def test_absolute_copyright_symlink_is_rooted_inside_extracted_filesystem(self):
        link = self.root / "usr" / "share" / "doc" / "nmap" / "copyright"
        internal = self.root / "usr" / "share" / "doc" / "nmap" / "copyright-data"
        internal.write_text("License: GPL-2+\n", encoding="utf-8")
        link.unlink()
        try:
            link.symlink_to("/usr/share/doc/nmap/copyright-data")
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is unavailable in this Windows environment")
        info = package_provenance.copyright_record(
            {"origin": "installed-dpkg-query", "binary_package": "nmap", "binary_version": "7.98+dfsg-1", "source_package": "nmap", "source_version": "7.98+dfsg-1", "architecture": "amd64", "dpkg_status": "ii "},
            self.root,
        )
        self.assertEqual(info["copyright_status"], "READ")
        self.assertEqual(info["license_declarations_raw"], ["GPL-2+"])

    def test_malformed_rows_and_unsafe_package_names_fail_closed(self):
        with self.assertRaises(package_provenance.ProvenanceError):
            package_provenance.parse_package_rows("bad\trow", origin="cached-deb")
        with self.assertRaises(package_provenance.ProvenanceError):
            package_provenance.parse_package_rows(
                "../escape\t1\tsource\t1\tamd64", origin="cached-deb"
            )


if __name__ == "__main__":
    unittest.main()
