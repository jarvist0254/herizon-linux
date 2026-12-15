from __future__ import annotations

import threading
import hashlib
import json
import os
from dataclasses import asdict

import pytest

from li.os_assistance_dispatch import AssistanceDispatch
from li.os_assistance_preferences import PreferencesStore
from li.os_assistance_protocol import RootRecord
from li.os_assistance_protocol import Citation, Receipt, TargetIdentity


CONTEXT = {"client": "bubble", "root_ids": [], "shell": "none"}


class _Manifest:
    def __init__(self):
        self.roots = {}
        self.effects = []

    def list_roots(self):
        return tuple(self.roots.values())

    def add_root(self, path):
        root = RootRecord("new-root", "b" * 64, str(path), 1)
        self.effects.append(("add", root.root_id))
        self.roots[root.root_id] = root
        return root

    def revoke_root(self, root_id):
        self.effects.append(("revoke", root_id))
        self.roots.pop(root_id, None)


class _Apps:
    pass


class _Knowledge:
    pass


def test_invalidation_after_authorization_but_before_effect_blocks_scope_grant(tmp_path):
    preferences = PreferencesStore(tmp_path / "state")
    preferences.load()
    manifest = _Manifest()
    dispatch = AssistanceDispatch(
        preferences,
        manifest=manifest,
        knowledge=_Knowledge(),
        apps=_Apps(),
        scope_inspector=lambda _path: "b" * 64,
    )
    prepared = dispatch.propose(
        {
            "capability_id": "scope.add",
            "target_id": "selected-directory",
            "arguments": {"uri": "file:///home/tester/Documents"},
        },
        CONTEXT,
    )
    authorized = threading.Event()
    resume = threading.Event()
    outcome = {}
    original_authorizer = dispatch._authorize

    def pause_after_authorization(proposal):
        original_authorizer(proposal)
        authorized.set()
        if not resume.wait(2):
            raise TimeoutError("test did not release the authorized request")

    dispatch.broker._assistance_authorizer = pause_after_authorization

    def confirm():
        try:
            outcome["result"] = dispatch.confirm(
                {"proposal_id": prepared["proposal"]["proposal_id"]}, CONTEXT
            )
        except BaseException as exc:
            outcome["error"] = exc

    worker = threading.Thread(target=confirm)
    worker.start()
    try:
        assert authorized.wait(2), "confirmation did not reach its authorizer"
        dispatch.invalidate_proposals()
    finally:
        resume.set()
        worker.join(2)

    assert not worker.is_alive()
    assert isinstance(outcome.get("error"), PermissionError)
    assert "result" not in outcome
    assert not manifest.effects
    assert not manifest.roots
    assert preferences.load().root_ids == ()


@pytest.mark.skipif(
    os.name != "posix" or not hasattr(os, "memfd_create"),
    reason="verified document snapshots require Linux memfd seals",
)
def test_file_open_uses_immutable_verified_snapshot_if_source_changes_during_launch(tmp_path):
    original = b"trusted guide bytes\n"
    source = tmp_path / "selected" / "guide.txt"
    source.parent.mkdir()
    source.write_bytes(original)
    stat_result = source.stat()
    citation = Citation(
        "selected-root",
        "guide.txt",
        1,
        len(original),
        stat_result.st_mtime_ns,
        hashlib.sha256(original).hexdigest(),
        "text",
    )

    root = RootRecord("selected-root", "c" * 64, str(source.parent), 1)

    class Manifest:
        def list_roots(self):
            return (root,)

        def root_path(self, root_id):
            assert root_id == root.root_id
            return source.parent

        def read_current(self, requested):
            assert requested == citation
            return requested

    app = TargetIdentity("application", "editor", "Text Editor", "e" * 64)

    class Apps:
        observed_bytes = None
        write_was_denied = False

        def snapshot(self, app_id):
            assert app_id == "editor"
            return app

        def open(self, app_id, expected, *, document_fd=None):
            assert app_id == "editor"
            assert expected == app
            assert document_fd is not None

            # Model a same-user writer replacing the verified path at the
            # exact point the registered editor receives its descriptor.
            source.write_bytes(b"attacker replaced bytes\n")
            try:
                os.write(document_fd, b"tamper")
            except OSError:
                self.write_was_denied = True
            os.lseek(document_fd, 0, os.SEEK_SET)
            self.observed_bytes = os.read(document_fd, 1024)
            return Receipt("apps.open", expected, {}, {"launch": "started"}, "observed", (), ())

    preferences = PreferencesStore(tmp_path / "state")
    preferences.load()
    preferences.set_root_ids((root.root_id,))
    apps = Apps()
    dispatch = AssistanceDispatch(
        preferences,
        manifest=Manifest(),
        knowledge=_Knowledge(),
        apps=apps,
    )
    prepared = dispatch.propose(
        {
            "capability_id": "files.open",
            "target_id": citation.root_id,
            "arguments": {"citation": json.dumps(asdict(citation)), "app_id": "editor"},
        },
        CONTEXT,
    )

    result = dispatch.confirm({"proposal_id": prepared["proposal"]["proposal_id"]}, CONTEXT)

    assert source.read_bytes() == b"attacker replaced bytes\n"
    assert apps.observed_bytes == original
    assert apps.write_was_denied
    assert result["receipt"]["state"] == "observed"
    assert result["receipt"]["after"]["read_only_snapshot"] is True
    assert result["receipt"]["after"]["snapshot_digest"] == citation.digest
