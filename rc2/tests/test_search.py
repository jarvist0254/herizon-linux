"""Regression checks for the installed native core's scoped indexing worker."""
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from li.os_core_policy import MountRecord, OwnerPolicy, PolicyEngine, discover_mounts
from li.os_core_service import CoreService
from li.system_file_search import SystemFileIndex


class ScopedIndexTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir="/tmp/lab")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.desktop = self.root / "Desktop"
        self.desktop.mkdir()
        self.documents = self.root / "Documents"
        self.documents.mkdir()
        self.file = self.desktop / "ALPHA_SAMPLE.txt"
        self.file.touch()
        self.added = self.documents / "BETA_SAMPLE.txt"
        self.added.write_text("Private until the owner adds Documents\n")
        self.policy = OwnerPolicy(mode="restricted", roots=[str(self.desktop)])
        self.mounts = discover_mounts(records=[MountRecord("fixture", str(self.root), "ext4", "rw")])
        self.index = SystemFileIndex(
            str(self.root / "index.sqlite"), self.engine(self.policy),
            io_idle=False, nice_value=0,
        )
        self.addCleanup(self.index.close)

    def engine(self, policy):
        return PolicyEngine(policy, mounts=self.mounts)

    def start(self):
        worker = self.index.start_background(seed_reason="service-start")
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(self.index.startup_error)

    def wait_for_idle(self):
        deadline = time.monotonic() + 5
        while self.index.background_running() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(self.index.background_running())

    def query(self, text):
        return self.index.search(text, mode="name")

    def rescan(self):
        fixture = SimpleNamespace(index=self.index)
        return CoreService._dispatch(fixture, "index.rescan", {}, None)

    def test_rescan_restarts_retired_worker_and_keeps_scope(self):
        self.start()
        self.assertEqual(self.query("ALPHA_SAMPLE")["returned"], 1)
        self.file.write_text("Current approved bytes")
        self.assertEqual(self.query("ALPHA_SAMPLE")["dropped"]["stale"], 1)
        self.assertGreater(self.rescan()["queued_dirs"], 0)
        self.wait_for_idle()
        hit, = self.query("ALPHA_SAMPLE")["hits"]
        self.assertEqual(hit["size"], self.file.stat().st_size)
        self.assertEqual(self.query("BETA_SAMPLE")["returned"], 0)

    def test_owner_addition_waits_for_resume_and_revocation_remains_current(self):
        self.start()
        new = self.policy.with_changes(generation=2, indexing_paused=True, roots=[str(self.documents)])
        self.index.adopt_policy(self.engine(new))
        self.assertEqual(self.query("ALPHA_SAMPLE")["returned"], 0)
        self.assertEqual(self.query("BETA_SAMPLE")["returned"], 0)
        self.assertTrue(self.query("BETA_SAMPLE")["partial"])
        self.assertTrue(self.index.is_paused())
        self.assertEqual(self.index.pending_dirs(), 0)
        self.index.adopt_policy(self.engine(new.with_changes(generation=3, indexing_paused=False)))
        self.index.resume()
        self.wait_for_idle()
        self.assertEqual(self.query("BETA_SAMPLE")["returned"], 1)
        self.assertEqual(self.query("ALPHA_SAMPLE")["returned"], 0)

    def test_seed_while_worker_is_retiring_is_not_lost(self):
        checked_empty = threading.Event()
        allow_return = threading.Event()
        original = self.index.run_batch

        def blocked_batch(*args, **kwargs):
            result = original(*args, **kwargs)
            if result["reason"] == "queue_empty" and not checked_empty.is_set():
                checked_empty.set()
                allow_return.wait(5)
            return result

        with patch.object(self.index, "run_batch", side_effect=blocked_batch):
            worker = self.index.start_background(seed_reason="service-start")
            try:
                self.assertTrue(checked_empty.wait(5))
                self.file.write_text("Present during retire")
                self.assertGreater(self.rescan()["queued_dirs"], 0)
            finally:
                allow_return.set()
                worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.query("ALPHA_SAMPLE")["hits"][0]["size"], self.file.stat().st_size)

    def test_explicit_disabled_and_shutdown_are_not_restarted(self):
        self.rescan()
        self.assertFalse(self.index.background_running())
        self.start()
        self.index.request_stop()
        self.rescan()
        self.assertFalse(self.index.background_running())


if __name__ == "__main__":
    unittest.main(verbosity=2)
