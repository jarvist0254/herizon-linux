"""Task-5 audit client handshake uses only injected, safe local seams."""
from __future__ import annotations

import json
from types import SimpleNamespace


class _Response:
    def __init__(self, value): self.value = value
    def __enter__(self): return self
    def __exit__(self, *_args): return False
    def read(self, _limit): return json.dumps(self.value).encode("utf-8")


def test_gateway_audit_analyzer_missing_or_invalid_capability_never_posts(monkeypatch):
    from li import cli
    calls = []
    monkeypatch.setattr(cli.power, "gateway_authorization_header", lambda: {"Authorization": "Bearer fake"})
    def open_(request, timeout):
        calls.append((request.get_method(), timeout))
        return _Response({"reviewed_read_only": {"version": 2}})
    monkeypatch.setattr(cli.urllib.request, "urlopen", open_)
    assert cli._gateway_audit_analyzer("src/audit.py", "/safe/project") is None
    assert calls == [("GET", 2)]


def test_gateway_audit_analyzer_requires_header_and_posts_exact_review_contract(monkeypatch):
    from li import cli
    calls = []
    monkeypatch.setattr(cli.power, "gateway_authorization_header", lambda: {})
    monkeypatch.setattr(cli.urllib.request, "urlopen", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("network")))
    assert cli._gateway_audit_analyzer("src/audit.py", "/safe/project") is None
    monkeypatch.setattr(cli.power, "gateway_authorization_header", lambda: {"Authorization": "Bearer fake"})
    responses = iter([
        {"version": 1, "reviewed_read_only": {"version": 1}},
        {"model": "farm/auto", "choices": [{"message": {"content": "static review"}}],
         "farm": {"reviewed_read_only": True, "checkpoint": None, "touched": [],
                  "route": {"selected_route": "farm/auto"}}},
    ])
    def open_(request, timeout):
        calls.append((request, timeout)); return _Response(next(responses))
    monkeypatch.setattr(cli.urllib.request, "urlopen", open_)
    monkeypatch.setattr("li.operator_catalog.operator_choices", lambda _path: (SimpleNamespace(route="farm/auto", display_name="Auto - fastest qualified option"),))
    result = cli._gateway_audit_analyzer("src/audit.py", "/safe/project")
    assert result == {"text": "static review", "provenance": "gateway:farm/auto", "route": "farm/auto", "friendly_route": "Auto - fastest qualified option"}
    assert [(item[0].get_method(), item[1]) for item in calls] == [("GET", 2), ("POST", 900)]
    post = json.loads(calls[1][0].data.decode("utf-8"))
    assert post["reviewed_read_only"] is True and post["routing_metadata"] == {"task_type": "read_only_audit", "needs_tools": True, "needs_write": False, "needs_test": False, "needs_review": True}
    assert json.dumps("src/audit.py") in post["messages"][0]["content"]
    assert calls[1][0].headers["Authorization"] == "Bearer fake"


def test_audit_factory_uses_persistent_state_and_file_service_refuses_overlap(monkeypatch, tmp_path):
    from li import cli
    from li.file_operations import FileOperationService
    project = tmp_path / "project"; project.mkdir()
    state = tmp_path / "persistent-state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    service = cli._audit_file_operation_factory(str(project))
    assert "audit_state" in str(service.state_root) and "persistent-state" in str(service.state_root)
    try:
        FileOperationService([project], state_root=project / "state")
    except ValueError:
        pass
    else:
        raise AssertionError("state root overlap accepted")
