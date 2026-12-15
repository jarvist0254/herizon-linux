"""Real Linux IPC, registry and current-file workflow; no guest GUI claim."""
import os
import socket

import pytest

from li.os_assistance_protocol import Receipt, TargetIdentity

pytestmark=pytest.mark.skipif(not hasattr(socket,'SO_PEERCRED'),reason='Requires real Linux transport and file descriptors')


def test_scope_search_snapshot_revoke_through_real_core_socket(tmp_path):
    from li.assistance_search import AssistanceSearch
    from li.command_knowledge import CommandKnowledge
    from li.file_manifest import FileManifest
    from li.os_assistance_client import AssistanceClient
    from li.os_assistance_dispatch import AssistanceDispatch
    from li.os_assistance_service import AssistanceService
    state=tmp_path/'state'; runtime=tmp_path/'run'
    docs=tmp_path/'selected'; docs.mkdir(mode=0o700)
    note=docs/'note.txt'; note.write_text('Sentinel recovery instructions\n')
    opened=[]
    class Apps:
        def snapshot(self, app_id):
            assert app_id=='editor'
            return TargetIdentity('application','editor','Text Editor','b'*64)
        def open(self, app_id, expected, *, document_fd):
            opened.append(os.pread(document_fd,1024,0))
            return Receipt('apps.open',expected,{}, {'window_id':'fixture-only'},'observed',(),())
    class Chooser:
        def confirm(self, proposal): return True
    def unexpected_model():
        pytest.fail('Selected-folder IPC work constructed an inference owner')
    manifest=FileManifest(tmp_path/'xdg-state',tmp_path/'cache')
    service=AssistanceService(runtime,state,model_factory=unexpected_model)
    dispatcher=AssistanceDispatch(service.preferences,manifest=manifest,
        knowledge=CommandKnowledge(tmp_path/'manuals'),apps=Apps())
    dispatcher.wire(service)
    client=AssistanceClient(runtime)
    search=AssistanceSearch(client,chooser=Chooser())
    service.start()
    try:
        root=search.add_selected_uri(docs.as_uri())
        page=search.search('Sentinel',[root.root_id])
        assert page.complete and len(page.results)==1
        hit=page.results[0]
        receipt=search.open_result(hit)
        assert receipt.state=='observed' and receipt.after['read_only_snapshot'] is True
        assert opened==[note.read_bytes()]
        before=note.stat()
        note.write_text('Replaced recovery instructions\n')
        os.utime(note,ns=(before.st_atime_ns,before.st_mtime_ns))
        with pytest.raises(PermissionError): search.open_result(hit)
        assert len(opened)==1
        removed=search.revoke_root(root.root_id)
        assert removed.state=='observed' and removed.after=={'registered':False}
        with pytest.raises(PermissionError): search.search('recovery',[root.root_id])
        assert not service.preferences.load().root_ids
    finally:
        service.stop()
        manifest.close()
