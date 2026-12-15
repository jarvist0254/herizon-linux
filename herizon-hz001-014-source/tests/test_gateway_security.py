"""Gateway authentication is fail-closed for the desktop control surface."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient


def _client(monkeypatch, tmp_path):
    from server import gateway
    from server.local_auth import LocalAuth
    from li.projects import ProjectStore

    # Security requests must not contend with an operator's durable journal.
    # This is a test-only isolated gateway state, not a production fallback.
    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(gateway, "ATTACHMENTS_ROOT", tmp_path / "attachments")
    monkeypatch.setattr(gateway, "_project_store", lambda: ProjectStore(tmp_path / "projects.sqlite3"))
    token_path = tmp_path / "gateway.token"
    token_path.write_text("test-desktop-bearer\n", encoding="utf-8")
    monkeypatch.setattr(gateway, "AUTH", LocalAuth(token_path, session_ttl_seconds=30))
    return TestClient(gateway.app, base_url="http://127.0.0.1:8077", raise_server_exceptions=False)


def test_authorized_task_snapshot_does_not_advertise_factory_as_available():
    from server.gateway import authorized_task_provider_snapshot

    snapshot = authorized_task_provider_snapshot()
    assert snapshot["local"]["status"] == "available"
    assert snapshot["factory"]["status"] == "unavailable"
    assert snapshot["factory"]["model"] == "NOT_CHECKED"
    assert snapshot["factory"]["capabilities"] == ("factory",)


def test_workspace_root_accepts_only_registered_safe_project_descendants(monkeypatch, tmp_path):
    from fastapi import HTTPException
    from server import gateway
    from li.projects import ProjectStore
    root = tmp_path / "project"; root.mkdir(); child = root / "src"; child.mkdir()
    other = tmp_path / "other"; other.mkdir()
    db = tmp_path / "projects.sqlite3"
    with ProjectStore(db) as store:
        store.add_project(root, "Project")
    monkeypatch.setattr(gateway, "_project_store", lambda: ProjectStore(db))
    monkeypatch.setattr(gateway.config, "WORKSPACE_DIR", tmp_path / "configured")
    assert gateway._workspace_root({"workspace": str(root)}) == root.resolve()
    assert gateway._workspace_root({"workspace": str(child)}) == child.resolve()
    with pytest.raises(HTTPException) as unregistered:
        gateway._workspace_root({"workspace": str(other)})
    assert unregistered.value.status_code == 403
    with pytest.raises(HTTPException) as protected:
        gateway._workspace_root({"workspace": "/"})
    assert protected.value.status_code == 403
    link = tmp_path / "link"
    try:
        link.symlink_to(root, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(HTTPException) as symlink:
        gateway._workspace_root({"workspace": str(link)})
    assert symlink.value.status_code == 403
    nested_link = tmp_path / "nested-link"
    nested_link.symlink_to(root, target_is_directory=True)
    with pytest.raises(HTTPException) as parent_symlink:
        gateway._workspace_root({"workspace": str(nested_link / "src")})
    assert parent_symlink.value.status_code == 403


def test_durable_chat_uses_its_project_instead_of_snapshotting_all_workspaces(monkeypatch, tmp_path):
    from server import gateway
    from li.projects import ProjectStore
    from li.conversations import ConversationStore
    root = tmp_path / "project"
    root.mkdir()
    projects_path = tmp_path / "projects.sqlite3"
    conversations_path = tmp_path / "conversations.sqlite3"
    with ProjectStore(projects_path) as projects:
        project = projects.add_project(root, "User project")
    conversations = ConversationStore(conversations_path)
    conversation = conversations.create("hello")
    conversations.associate_project(conversation.id, project.id)
    conversations.close()
    monkeypatch.setattr(gateway, "_project_store", lambda: ProjectStore(projects_path))
    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", conversations_path)
    assert gateway._workspace_root({"conversation_id": conversation.id}) == root.resolve()


def test_workspace_root_normalizes_registered_native_windows_spelling_before_resolve(monkeypatch, tmp_path):
    from fastapi import HTTPException
    from li import projects
    from li.projects import ProjectStore
    from server import gateway

    root = tmp_path / "registered"; root.mkdir()
    stale = tmp_path / "stale"; stale.mkdir()
    db = tmp_path / "projects.sqlite3"
    with ProjectStore(db) as store:
        store.add_project(stale, "Stale")
        store.add_project(root, "Registered")
    stale.rmdir()
    original = projects.canonical_project_root
    native = r"C:\Safe\Registered"
    monkeypatch.setattr(projects, "canonical_project_root", lambda value: str(root.resolve()) if str(value) == native else original(value))
    monkeypatch.setattr(gateway, "_project_store", lambda: ProjectStore(db))

    assert gateway._workspace_root({"workspace": native}) == root.resolve()
    with ProjectStore(db) as store:
        assert {item.name for item in store.list()} == {"Stale", "Registered"}
    with pytest.raises(HTTPException) as unregistered:
        gateway._workspace_root({"workspace": r"C:\Safe\Other"})
    assert unregistered.value.status_code == 403


@pytest.mark.parametrize(("method", "path", "body"), [
    ("GET", "/health", None),
    ("GET", "/v1/models", None),
    ("GET", "/v1/conversations", None),
    ("POST", "/v1/conversations", {"title": "blocked"}),
    ("POST", "/v1/conversations/missing/resume", None),
    ("POST", "/v1/conversations/missing/attachments", {}),
    ("GET", "/v1/attachments/missing", None),
    ("DELETE", "/v1/attachments/missing", None),
    ("POST", "/v1/generations", {"model": "farm/auto", "messages": []}),
    ("GET", "/v1/generations/missing/events", None),
    ("POST", "/v1/generations/missing/cancel", None),
    ("POST", "/v1/model-sets/missing/load", {}),
    ("POST", "/v1/local-inference/stop", {}),
    ("POST", "/v1/local-retrieval/search", {"query": "secret"}),
    ("POST", "/v1/local-retrieval/refresh", {}),
    ("POST", "/v1/discovery/find", {"description": "find this", "project_root": "/tmp"}),
    ("GET", "/v1/discovery/status", None),
    ("POST", "/farm/rollback", {"checkpoint": "anything"}),
    ("POST", "/v1/chat/completions", {"model": "farm/auto", "messages": []}),
])
def test_sensitive_route_matrix_rejects_missing_or_invalid_bearer(monkeypatch, tmp_path, method, path, body):
    """Removing an auth check from any protected matrix row must fail this test."""
    client = _client(monkeypatch, tmp_path)
    kwargs = {} if body is None else {"json": body}

    missing = client.request(method, path, **kwargs)
    invalid = client.request(method, path, headers={"Authorization": "Bearer wrong"}, **kwargs)

    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"


def test_bootstrap_is_token_free_while_same_origin_console_session_is_narrow(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)

    bootstrap = client.get("/v1/desktop/bootstrap")
    assert bootstrap.status_code == 200
    rendered = json.dumps(bootstrap.json())
    assert "test-desktop-bearer" not in rendered
    assert "token" not in rendered.lower()

    page = client.get("/")
    assert page.status_code == 200
    assert "gateway_session" in page.headers.get("set-cookie", "")
    assert "test-desktop-bearer" not in page.text
    csp = page.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "unsafe-inline" not in csp
    nonce = page.text.split('<style nonce="', 1)[1].split('"', 1)[0]
    assert f"style-src 'nonce-{nonce}'" in csp
    assert f"script-src 'nonce-{nonce}'" in csp
    assert f'<script nonce="{nonce}">' in page.text

    assert client.get("/v1/conversations").status_code == 200
    # Sessions keep the browser console narrow: they cannot use the job API.
    assert client.post("/v1/generations", json={"model": "farm/auto", "messages": []}).status_code == 401


@pytest.mark.parametrize(("headers", "status"), [
    ({"Host": "evil.example"}, 400),
    ({"Origin": "https://evil.example"}, 403),
    ({"Host": "127.0.0.1:8077", "Origin": "http://localhost:8077"}, 403),
])
def test_loopback_host_and_same_origin_gate_reject_spoofed_requests(monkeypatch, tmp_path, headers, status):
    client = _client(monkeypatch, tmp_path)
    response = client.get("/v1/desktop/bootstrap", headers=headers)
    assert response.status_code == status
    assert response.headers.get("access-control-allow-origin") != "*"


def test_browser_preflight_is_exact_origin_and_never_wildcard(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    good = client.options("/v1/conversations", headers={
        "Origin": "http://127.0.0.1:8077", "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization, content-type",
    })
    bad = client.options("/v1/conversations", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "GET",
    })
    assert good.status_code == 204
    assert good.headers["access-control-allow-origin"] == "http://127.0.0.1:8077"
    assert good.headers["access-control-allow-credentials"] == "true"
    assert bad.status_code == 403


@pytest.mark.parametrize("value", [
    "https://evil.example/", "//evil.example/", "C:\\temp\\gateway", "../state/gateway.token",
    "/v1/../state/gateway.token", "/v1/desktop/bootstrap?token=leak",
])
def test_renderer_paths_reject_external_absolute_and_traversal_forms(value):
    from server.local_auth import renderer_path

    with pytest.raises(ValueError):
        renderer_path(value)


def test_discovery_routes_are_bearer_only_and_reject_unknown_input(monkeypatch, tmp_path):
    from li import qrag_client
    client = _client(monkeypatch, tmp_path)
    token = {"Authorization": "Bearer test-desktop-bearer"}

    assert client.post("/v1/discovery/find", json={"description": "needle", "surprise": 1}, headers=token).status_code == 422
    monkeypatch.setattr(qrag_client, "status", lambda: {"qrag_ready": False, "last_status": "not_checked"})
    response = client.get("/v1/discovery/status", headers=token)
    assert response.status_code == 200
    assert response.json() == {"qrag_ready": False, "last_status": "not_checked"}


def test_reviewed_read_only_capability_is_bearer_only_and_token_free(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    assert client.get("/v1/capabilities").status_code == 401
    response = client.get("/v1/capabilities", headers={"Authorization": "Bearer test-desktop-bearer"})
    assert response.status_code == 200
    assert response.json() == {"version": 1, "reviewed_read_only": {"version": 1, "schema": "reviewed_read_only_v1"}}
    assert "test-desktop-bearer" not in response.text


def test_project_routes_need_session_and_legacy_file_mutations_are_gone(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    assert client.get("/v1/projects").status_code == 401
    client.get("/")
    assert client.get("/v1/projects").status_code == 200
    for route in ("create", "amend", "restore"):
        response = client.post(f"/v1/files/{route}", json={"forged": "payload"})
        assert response.status_code == 410
        assert response.json() == {
            "error_code": "LEGACY_FILE_MUTATION_DISABLED",
            "message": "Use a task-bound recoverable file transaction.",
            "replacement": "/v1/goals/file-transactions/prepare",
        }


def test_project_registration_selects_fresh_state_and_rejects_untrusted_fields(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path); client.get("/")
    root = tmp_path / "registered"; root.mkdir()
    created = client.post("/v1/projects/select", json={"root": str(root), "name": "Registered"})
    assert created.status_code == 200 and created.json()["active"] is True
    assert client.post("/v1/projects/select", json={"root": str(root), "name": "Registered", "surprise": 1}).status_code == 422
    assert client.post("/v1/files/find", json={"query": "x", "max_files": True}).status_code == 422


def test_client_project_routes_replace_any_durable_project_store_with_tmp_store(monkeypatch, tmp_path):
    from li.projects import ProjectStore
    from server import gateway

    monkeypatch.setattr(gateway, "_project_store", lambda: (_ for _ in ()).throw(AssertionError("durable project store used")))
    client = _client(monkeypatch, tmp_path); client.get("/")
    root = tmp_path / "isolated-project"; root.mkdir()
    response = client.post("/v1/projects/select", json={"root": str(root), "name": "Isolated"})
    assert response.status_code == 200
    with ProjectStore(tmp_path / "projects.sqlite3") as store:
        assert store.current().name == "Isolated"


def test_desktop_scope_reports_explicit_not_checked_unavailable(monkeypatch, tmp_path):
    from li.file_operations import DesktopUnavailable
    client = _client(monkeypatch, tmp_path); client.get("/")
    root = tmp_path / "registered"; root.mkdir()
    client.post("/v1/projects/select", json={"root": str(root), "name": "Registered"})
    monkeypatch.setattr("li.file_operations.KnownFolderDesktop.desktop",
                        lambda self: (_ for _ in ()).throw(DesktopUnavailable("forced")))
    response = client.post("/v1/files/find", json={"query": "x", "scope": "desktop"})
    assert response.status_code == 503 and response.json()["detail"]["truth"] == "NOT_CHECKED"


def test_desktop_find_without_active_project_does_not_404(monkeypatch, tmp_path):
    from li.file_operations import DesktopUnavailable
    client = _client(monkeypatch, tmp_path); client.get("/")
    monkeypatch.setattr("li.file_operations.KnownFolderDesktop.desktop",
                        lambda self: (_ for _ in ()).throw(DesktopUnavailable("forced")))
    response = client.post("/v1/files/find", json={"query": "resume", "scope": "desktop"})
    assert response.status_code == 503
    assert response.json()["detail"]["truth"] == "NOT_CHECKED"
