"""Regression tests for path validator repairs (destination mapping and attachment paths).

These tests must be added and executed (RED) BEFORE any implementation change.
"""

import unittest

from li.portable_bundle import (
    validate_attachment_relative_path,
    validate_destination_mapping,
)


class TestPathRegressions(unittest.TestCase):
    # --- Destination mapping regressions for absolute form (Windows drive, UNC, POSIX) ---

    def test_destination_rejects_windows_single_backslash_root_drive_relative(self):
        # chr(92)+'root'+chr(92)+'project' with allowed chr(92)+'root'
        # Single-backslash root is drive-relative on Windows, NOT fully qualified absolute.
        target = chr(92) + "root" + chr(92) + "project"
        allowed = [chr(92) + "root"]
        ok, err = validate_destination_mapping(target, allowed)
        self.assertFalse(ok, f"Drive-relative single-backslash target was accepted: {err}")
        if err:
            self.assertIn("absolute", err.lower())

    def test_destination_accepts_windows_drive_absolute_forward_slash(self):
        # C:/safe/project under C:/safe
        target = "C:/safe/project"
        allowed = ["C:/safe"]
        ok, err = validate_destination_mapping(target, allowed)
        self.assertTrue(ok, f"Valid Windows drive absolute C:/ was refused: {err}")
        self.assertIsNone(err)

    def test_destination_accepts_windows_drive_absolute_backslash(self):
        # C:\safe\project under C:\safe
        target = "C:\\safe\\project"
        allowed = ["C:\\safe"]
        ok, err = validate_destination_mapping(target, allowed)
        self.assertTrue(ok, f"Valid Windows drive absolute C:\\ was refused: {err}")
        self.assertIsNone(err)

    def test_destination_accepts_posix_absolute(self):
        # /safe/project under /safe
        target = "/safe/project"
        allowed = ["/safe"]
        ok, err = validate_destination_mapping(target, allowed)
        self.assertTrue(ok, f"Valid POSIX absolute was refused: {err}")
        self.assertIsNone(err)

    def test_destination_accepts_complete_unc_with_server_share_path(self):
        # Construct with chr(92)*2 prefixes; must be complete server+share+path
        target = chr(92) * 2 + "server" + chr(92) + "share" + chr(92) + "project"
        allowed = [chr(92) * 2 + "server" + chr(92) + "share"]
        ok, err = validate_destination_mapping(target, allowed)
        self.assertTrue(ok, f"Complete UNC target was refused: {err}")
        self.assertIsNone(err)

    def test_destination_rejects_incomplete_unc_server_only(self):
        # Server-only UNC is incomplete, must refuse
        target = chr(92) * 2 + "server"
        allowed = [chr(92) * 2 + "server"]
        ok, err = validate_destination_mapping(target, allowed)
        self.assertFalse(ok, f"Incomplete UNC server-only was accepted: {err}")

    # --- Attachment relative path regressions for segments ending dot or ASCII space ---

    def test_attachment_rejects_final_segment_ending_dot(self):
        ok, err = validate_attachment_relative_path("docs/file.")
        self.assertFalse(ok, f"Segment ending dot was accepted: {err}")
        if err:
            self.assertIn("ending with '.'", err)

    def test_attachment_rejects_final_segment_ending_ascii_space(self):
        # docs/fileSPACE
        ok, err = validate_attachment_relative_path("docs/file ")
        self.assertFalse(ok, f"Segment ending ASCII space was accepted: {err}")

    def test_attachment_rejects_simple_file_ending_ascii_space(self):
        # trailing space on final segment
        ok, err = validate_attachment_relative_path("file ")
        self.assertFalse(ok, f"File segment ending space was accepted: {err}")

    def test_attachment_rejects_middle_segment_ending_ascii_space(self):
        ok, err = validate_attachment_relative_path("dir /file.txt")
        self.assertFalse(ok, f"Middle segment ending space was accepted: {err}")

    def test_attachment_rejects_segment_ending_dot_and_space(self):
        ok, err = validate_attachment_relative_path("docs/file. ")
        self.assertFalse(ok, f"Segment ending dot+space was accepted: {err}")

    def test_attachment_rejects_dotdot_space_alias(self):
        # ..SPACE alias: segment that would be traversal alias if spaces ignored
        # split on \\/ gives a segment '.. '
        ok, err = validate_attachment_relative_path("dir/.. /file.txt")
        self.assertFalse(ok, f"..SPACE alias traversal segment was accepted: {err}")

    def test_attachment_accepts_clean_relative_paths(self):
        # Control: these must still pass to avoid blanket refusal
        for p in ["documents/spec.pdf", "data/file.txt", "a/b/c.log"]:
            ok, err = validate_attachment_relative_path(p)
            self.assertTrue(ok, f"Clean path '{p}' was refused: {err}")
            self.assertIsNone(err)


if __name__ == "__main__":
    unittest.main()
