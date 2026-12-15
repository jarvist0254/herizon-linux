"""Non-live Desktop operator gateway contracts."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


class _Choice:
    def __init__(self, route="farm/arm:arm25", *, available=True, tags=("tag-a",), name="Fast test-and-fix"):
        self.route, self.available, self.tags, self.display_name = route, available, tags, name
        self.number, self.reason = 3, "requires evidence" if not available else None


class _Service:
    def __init__(self, choice): self.choice, self.calls = choice, []
    def resolve_result(self, route):
        self.calls.append(route)
        return type("Resolution", (), {"kind": "ok" if route == self.choice.route else "invalid", "choice": self.choice if route == self.choice.route else None})()
    def current(self): return self.choice


class _Controller:
    def __init__(self, *, managed=None, receipt=None):
        self.managed = managed or type("Managed", (), {"kind": "valid", "route": "farm/arm:arm25", "tags": ("tag-a",)})()
        self.receipt = receipt or type("Receipt", (), {"status": "loaded", "tags": ("tag-a",), "attempted": ("tag-a",), "cleanup_failed": (), "error": None})()
        self.calls = []
    def load(self, choice, *, force, commit=None): self.calls.append(("load", choice.route, force)); return self.receipt
    def switch(self, choice, *, force, commit=None): self.calls.append(("switch", choice.route, force)); return self.receipt
    def unload(self, *, all, force): self.calls.append(("unload", all, force)); return self.receipt
    def read_managed(self): return self.managed


def _client(monkeypatch, tmp_path):
    from server import gateway
    from server.local_auth import LocalAuth
    token_path = tmp_path / "gateway.token"; token_path.write_text("desktop-test-token", encoding="utf-8")
    monkeypatch.setattr(gateway, "AUTH", LocalAuth(token_path))
    return TestClient(gateway.app, base_url="http://127.0.0.1:8077", raise_server_exceptions=False)


def test_desktop_selection_replaces_residency_instead_of_only_loading():
    from server import gateway
    controller = _Controller()
    gateway._desktop_lifecycle_action({"route": "farm/arm:arm25", "confirm": True},
                                     "load-selected", service=_Service(_Choice()), controller=controller)
    assert controller.calls == [("switch", "farm/arm:arm25", False)]


def test_desktop_loads_catalog_huggingface_route_but_rejects_traversal():
    from server import gateway
    from fastapi import HTTPException
    route = "ollama:hf.co/owner/model-GGUF:model.Q4_K_M"
    controller = _Controller()
    result = gateway._desktop_lifecycle_action({"route": route, "confirm": True}, "load-selected",
                                               service=_Service(_Choice(route)), controller=controller)
    assert result["status"] == "loaded"
    assert controller.calls == [("switch", route, False)]
    for invalid in ("ollama:hf.co/../secret", "ollama:hf.co//model", "ollama:/absolute", "ollama:hf.co/model?token=abc"):
        refused = _Controller()
        with pytest.raises(HTTPException):
            gateway._desktop_lifecycle_action({"route": invalid, "confirm": True}, "load-selected",
                                              service=_Service(_Choice(invalid)), controller=refused)
        assert refused.calls == []


def test_desktop_lifecycle_requires_literal_confirmation_and_rejects_force_before_any_port_call():
    from fastapi import HTTPException
    from server import gateway
    controller = _Controller(); service = _Service(_Choice())
    for body in ({"route": "farm/arm:arm25", "confirm": False}, {"route": "farm/arm:arm25", "confirm": True, "force": False}):
        with pytest.raises(HTTPException) as rejected:
            gateway._desktop_lifecycle_action(body, "load-selected", service=service, controller=controller)
        assert rejected.value.status_code == 422
    assert controller.calls == []


def test_desktop_lifecycle_refuses_unknown_unavailable_and_selected_managed_route_mismatch():
    from fastapi import HTTPException
    from server import gateway
    controller = _Controller(); service = _Service(_Choice())
    with pytest.raises(HTTPException):
        gateway._desktop_lifecycle_action({"route": "farm/unknown", "confirm": True}, "load-selected", service=service, controller=controller)
    unavailable = _Service(_Choice(available=False))
    with pytest.raises(HTTPException):
        gateway._desktop_lifecycle_action({"route": "farm/arm:arm25", "confirm": True}, "load-selected", service=unavailable, controller=controller)
    mismatch = _Controller(managed=type("Managed", (), {"kind": "valid", "route": "farm/arm:arm12", "tags": ("tag-b",)})())
    with pytest.raises(HTTPException) as refused:
        gateway._desktop_lifecycle_action({"route": "farm/arm:arm25", "confirm": True}, "unload-selected", service=service, controller=mismatch)
    assert refused.value.status_code == 409
    assert mismatch.calls == []


def test_desktop_lifecycle_projects_auto_deferred_tournament_refusal_and_all_release_without_secrets():
    from server import gateway
    auto = _Choice("farm/auto", tags=(), name="Auto - fastest qualified option")
    deferred = _Controller(receipt=type("Receipt", (), {"status": "deferred", "tags": (), "attempted": (), "cleanup_failed": (), "error": None})())
    payload = gateway._desktop_lifecycle_action({"route": "farm/auto", "confirm": True}, "load-selected", service=_Service(auto), controller=deferred)
    assert payload == {"status": "deferred", "route": "farm/auto", "display_name": auto.display_name, "tags": [], "attempted": [], "cleanup_failed": [], "error": None}
    refused = _Controller(receipt=type("Receipt", (), {"status": "refused", "tags": (), "attempted": (), "cleanup_failed": (), "error": "token=secret"})())
    payload = gateway._desktop_lifecycle_action({"route": "farm/arm:arm25", "confirm": True}, "load-selected", service=_Service(_Choice()), controller=refused)
    assert payload["status"] == "refused" and "secret" not in str(payload)
    all_release = _Controller(receipt=type("Receipt", (), {"status": "unloaded", "tags": ("tag-a",), "attempted": ("tag-a",), "cleanup_failed": (), "error": None})())
    payload = gateway._desktop_lifecycle_action({"confirm": True}, "unload-all", service=_Service(_Choice()), controller=all_release)
    assert payload["status"] == "unloaded"
    assert all_release.calls == [("unload", True, False)]


def test_desktop_status_is_path_free_and_marks_missing_dependencies_not_checked():
    from server import gateway
    status = gateway._desktop_status_payload(service=type("Service", (), {"current": lambda self: _Choice()})(),
                                             controller=type("Controller", (), {"read_managed": lambda self: type("Managed", (), {"kind": "corrupt", "route": None, "tags": ()})()})(),
                                             project_store=lambda: (_ for _ in ()).throw(OSError("E:/private/project")),
                                             residency=lambda: (_ for _ in ()).throw(OSError("token=secret")),
                                             tournament=lambda: (_ for _ in ()).throw(OSError("hidden")))
    assert status["project"] == "NOT_CHECKED"
    assert status["discovery"]["truth"] == "NOT_CHECKED"
    assert status["managed"]["kind"] == "corrupt"
    assert status["residency"] == "NOT_CHECKED"
    assert status["tournament"] == "NOT_CHECKED"
    assert "private" not in str(status) and "secret" not in str(status)


def test_authenticated_desktop_endpoints_route_only_literal_confirmed_controls(monkeypatch, tmp_path):
    from li import cli
    from server import gateway
    service, controller = _Service(_Choice()), _Controller()
    monkeypatch.setattr(cli, "_operator_service", lambda: service)
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: controller)
    client = _client(monkeypatch, tmp_path)
    headers = {"Authorization": "Bearer desktop-test-token"}
    assert client.post("/v1/desktop/operator/load-selected", json={"route": "farm/arm:arm25", "confirm": True}).status_code == 401
    assert client.post("/v1/desktop/operator/load-selected", json={"route": "farm/arm:arm25", "confirm": False}, headers=headers).status_code == 422
    loaded = client.post("/v1/desktop/operator/load-selected", json={"route": "farm/arm:arm25", "confirm": True}, headers=headers)
    assert loaded.status_code == 200 and loaded.json()["status"] == "loaded"
    all_release = client.post("/v1/desktop/operator/unload-all", json={"confirm": True}, headers=headers)
    assert all_release.status_code == 200 and controller.calls[-1] == ("unload", True, False)
    assert client.post("/v1/desktop/operator/unload-all", json={"confirm": True, "force": False}, headers=headers).status_code == 422


def test_authenticated_desktop_status_is_explicit_not_checked_without_leaking_roots(monkeypatch, tmp_path):
    from li import cli
    from server import gateway
    monkeypatch.setattr(cli, "_operator_service", lambda: type("Service", (), {"current": lambda self: _Choice()})())
    monkeypatch.setattr(cli, "_lifecycle_controller", lambda: type("Controller", (), {"read_managed": lambda self: type("Managed", (), {"kind": "missing", "route": None, "tags": ()})()})())
    monkeypatch.setattr(cli, "_runner_pids", lambda: ())
    monkeypatch.setattr(gateway, "_project_store", lambda: (_ for _ in ()).throw(OSError("E:/private/project")))
    monkeypatch.setattr(gateway.runtime, "loaded_models", lambda: (_ for _ in ()).throw(OSError("secret")))
    client = _client(monkeypatch, tmp_path)
    assert client.get("/v1/desktop/status").status_code == 401
    response = client.get("/v1/desktop/status", headers={"Authorization": "Bearer desktop-test-token"})
    assert response.status_code == 200
    assert response.json()["project"] == "NOT_CHECKED"
    assert response.json()["residency"] == "NOT_CHECKED"
    assert "private" not in response.text and "secret" not in response.text


def test_desktop_status_redacts_untrusted_project_label_but_keeps_unavailable_refresh_truth(tmp_path):
    from li.projects import ProjectStore
    from server import gateway
    root = tmp_path / "project"; root.mkdir()
    database = tmp_path / "projects.sqlite3"
    with ProjectStore(database) as store:
        project = store.add_project(root, "token secret E:/private-root", active=True)
        store.record_refresh(project.id, status="unavailable", truth="NOT_CHECKED", complete=False)
    status = gateway._desktop_status_payload(
        service=type("Service", (), {"current": lambda self: _Choice()})(),
        controller=type("Controller", (), {"read_managed": lambda self: type("Managed", (), {"kind": "missing", "route": None, "tags": ()})()})(),
        project_store=lambda: ProjectStore(database), residency=lambda: (), tournament=lambda: ())
    assert status["project"] == "NOT_CHECKED"
    assert status["discovery"] == {"status": "unavailable", "truth": "NOT_CHECKED", "bounds": {"retrieval_count": 0, "complete": False}}
    assert not any(fragment in str(status) for fragment in ("token", "secret", "private", "E:/"))


def test_desktop_status_projects_valid_friendly_name_with_unavailable_refresh_truth(tmp_path):
    from li.projects import ProjectStore
    from server import gateway
    root = tmp_path / "project"; root.mkdir(); database = tmp_path / "projects.sqlite3"
    with ProjectStore(database) as store:
        project = store.add_project(root, "Demo Project", active=True)
        store.record_refresh(project.id, status="unavailable", truth="NOT_CHECKED", complete=False, mode="manifest_then_live")
    status = gateway._desktop_status_payload(
        service=type("Service", (), {"current": lambda self: _Choice()})(),
        controller=type("Controller", (), {"read_managed": lambda self: type("Managed", (), {"kind": "missing", "route": None, "tags": ()})()})(),
        project_store=lambda: ProjectStore(database), residency=lambda: (), tournament=lambda: ())
    assert status["project"] == {"id": project.id, "name": "Demo Project"}
    assert status["discovery"]["truth"] == "NOT_CHECKED"
    assert status["discovery"] == {"status": "unavailable", "truth": "NOT_CHECKED",
                                   "mode": "manifest_then_live",
                                   "bounds": {"retrieval_count": 0, "complete": False}}
def test_lifecycle_endpoints_do_not_run_blocking_controls_on_event_loop(monkeypatch):
    import asyncio
    import threading
    from server import gateway
    owner = threading.get_ident()
    class Request:
        async def json(self): return {"confirm": True}
    def action(body, operation):
        assert threading.get_ident() != owner
        return {"status": "unloaded"}
    monkeypatch.setattr(gateway, "_desktop_lifecycle_action", action)
    for endpoint in (gateway.desktop_load_selected, gateway.desktop_unload_selected, gateway.desktop_unload_all):
        asyncio.run(endpoint(Request()))
