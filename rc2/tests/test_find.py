"""Replay the real native hit through search, wire encoding and the open effect."""
import hashlib
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from li.assistance_session import expected_session_token_from_env
from li.file_manifest import FileManifest
from li.os_assistance_client import AssistanceClient
from li.os_assistance_protocol import Receipt, TargetIdentity
from li.os_assistance_service import AssistanceService, build_session_adapters
from li.os_controller import CommandCenter
from li.os_core_client import CoreError
from li.os_core_service import PROTOCOL_VERSION, ProtocolError, validate_request
from li.os_core_settings import CoreSearchProvider
from li import rc_terminal


NATIVE = json.loads(Path(__file__).with_name("r8-native-find.json").read_text())
HIT = NATIVE["hits"][0]
CONTENTS = b"ALPHA_SAMPLE disposable offline fixture\n"


class NativeFixture:
    def __init__(self):
        self.read_bounds = []
        self.error = None

    def policy_status(self):
        return {"mode": "restricted", "roots": [str(Path(HIT["path"]).parent)], "generation": 2}

    def search(self, query, **options):
        assert query == "ALPHA_SAMPLE"
        return NATIVE

    def read(self, path, **arguments):
        self.read_bounds.append(arguments["max_bytes"])
        request = dict(version=PROTOCOL_VERSION, request_id="fixture-read", action="read", path=path, **arguments)
        try:
            validate_request(request)
        except ProtocolError as invalid:
            raise CoreError(invalid.code, str(invalid)) from invalid
        if self.error:
            raise CoreError(self.error, "fixture refused a current-file check")
        assert path == HIT["path"]
        assert arguments["expect_size"] == HIT["size"]
        assert arguments["expect_mtime_ns"] == HIT["mtime_ns"]
        assert arguments["expect_hash"] == hashlib.sha256(CONTENTS).hexdigest() == HIT["content_hash"]
        return {"data": CONTENTS[:arguments["max_bytes"]], "content_hash": HIT["content_hash"],
                "size": HIT["size"],
                "policy": {"generation": 2}, "truncated": arguments["max_bytes"] < len(CONTENTS)}


class EditorFixture:
    def __init__(self):
        self.opened = []

    def snapshot(self, app_id):
        assert app_id == "editor"
        return TargetIdentity("application", app_id, "Fixture editor", "a" * 64)

    def open(self, app_id, target, *, document_fd):
        self.opened.append(os.pread(document_fd, 256, 0))
        return Receipt("apps.open", target, {}, {}, "observed", (), ())


class FindTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir="/tmp/lab")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        affinity = expected_session_token_from_env(os.environ)
        service = AssistanceService(root / "run" / "herizon", root / "state" / "herizon",
                                    model_factory=lambda: self.fail("Verified search should never use the model"),
                                    session_token=affinity)
        manifest = FileManifest(root / "state", root / "cache")
        self.native = NativeFixture()
        self.editor = EditorFixture()
        self.dispatch = build_session_adapters(
            service.preferences, manifest=manifest, knowledge=None, apps=self.editor,
            qt_call=lambda callback: callback(), core_provider=CoreSearchProvider(client=self.native),
        )
        self.dispatch.wire(service)
        service.start()
        self.addCleanup(manifest.close)
        self.addCleanup(service.stop)
        self.client = CommandCenter(state_dir=service.state_dir, client=AssistanceClient(
            service.runtime_dir, expected_session_token=affinity))
        self.addCleanup(self.client.close)

    def test_real_hit_crosses_find_ipc_and_reviewed_open_keeps_all_proofs(self):
        reply = self.client.request("/find ALPHA_SAMPLE")
        self.assertIn(HIT["path"], reply["answer"])
        self.assertIn("identity verified", reply["answer"])
        self.assertIn("Search is incomplete", reply["answer"])
        action, = reply["actions"]
        self.assertEqual(self.native.read_bounds, [1])
        proposal = action["proposal"]
        # The real confirm path is invoked on this owned test fixture only.
        result = self.dispatch.confirm({"proposal_id": proposal["proposal_id"]}, {})
        self.assertEqual(result["state"], "observed")
        self.assertEqual(self.native.read_bounds, [1, 1, 1, 1_048_577, 1])
        self.assertEqual(self.editor.opened, [CONTENTS])

    def test_unavailable_or_stale_optional_proof_keeps_hit_and_no_action(self):
        for code in ("service_unavailable", "stale_identity"):
            with self.subTest(code=code):
                self.native.error = code
                reply = self.client.request("/find ALPHA_SAMPLE")
                self.assertIn(HIT["path"], reply["answer"])
                self.assertEqual(reply["actions"], [])
                self.assertEqual(self.editor.opened, [])

    def test_noninteractive_find_displays_hit_without_an_executable_proposal(self):
        session = rc_terminal.Session(self.client, SimpleNamespace(approval="ask", voice=False), False)
        reply, streamed = session.turn("/find ALPHA_SAMPLE", False)
        self.assertEqual(rc_terminal.rc(reply), 0)
        self.assertIn(HIT["path"], reply["answer"])
        self.assertEqual(reply["actions"], [])
        self.assertFalse(streamed)
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(rc_terminal.emit(reply, True), 0)
        document = json.loads(output.getvalue())
        self.assertTrue(document["ok"])
        self.assertIn(HIT["path"], document["answer"])
        self.assertNotIn("proposal_id", output.getvalue())
        self.assertEqual(self.editor.opened, [])

    def test_interactive_find_displays_hit_before_optional_review(self):
        session = rc_terminal.Session(self.client, SimpleNamespace(approval="ask", voice=False), True)
        output = io.StringIO()

        def decline(_, result, interactive):
            self.assertTrue(interactive)
            self.assertIn(HIT["path"], output.getvalue())
            self.assertEqual(len(result["actions"]), 1)
            return rc_terminal.refuse("Cancelled")

        with redirect_stdout(output), patch.object(rc_terminal, "review", side_effect=decline) as review:
            reply, _ = session.turn("/find ALPHA_SAMPLE", True)
        review.assert_called_once()
        self.assertEqual(reply["message"], "Cancelled")
        self.assertEqual(self.editor.opened, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
