"""Gateway conversation controls share the durable local journal."""
from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient


class _Request:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def test_new_desktop_conversation_retains_the_active_project(monkeypatch, tmp_path):
    from server import gateway
    from li.projects import ProjectStore
    root = tmp_path / "project"
    root.mkdir()
    projects_path = tmp_path / "projects.sqlite3"
    with ProjectStore(projects_path) as store:
        project = store.add_project(root, "Selected project", active=True)
    monkeypatch.setattr(gateway, "_project_store", lambda: ProjectStore(projects_path))
    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    response = asyncio.run(gateway.create_conversation(_Request({"title": "hello"})))
    conversation = json.loads(response.body)["conversation"]
    assert conversation["project_id"] == project.id
    assert gateway._workspace_root({"conversation_id": conversation["id"]}) == root.resolve()


def _authenticated_client(monkeypatch, tmp_path, gateway):
    from server.local_auth import LocalAuth

    token = "T" * 43
    token_path = tmp_path / "test-gateway.token"
    token_path.write_text(token, encoding="ascii")
    monkeypatch.setattr(gateway, "AUTH", LocalAuth(token_path))
    return TestClient(gateway.app, raise_server_exceptions=False,
                      headers={"host": "127.0.0.1:8077", "authorization": f"Bearer {token}"})


def test_gateway_creates_and_lists_durable_conversations(monkeypatch, tmp_path):
    from server import gateway

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")

    created = asyncio.run(gateway.create_conversation(_Request({"title": "Desktop handoff"})))
    listed = asyncio.run(gateway.list_conversations())

    created_payload = json.loads(created.body)
    assert created_payload["conversation"]["title"] == "Desktop handoff"
    assert listed["data"] == [created_payload["conversation"]]


def test_gateway_resume_returns_recent_durable_transcript(monkeypatch, tmp_path):
    from li.conversations import ConversationStore
    from server import gateway

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("Resume me")
    store.append_message(conversation.id, "user", "first question", None)
    store.append_message(conversation.id, "assistant", "first answer", "winner")
    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")

    response = asyncio.run(gateway.resume_conversation(conversation.id))

    payload = json.loads(response.body)
    assert payload["conversation"]["id"] == conversation.id
    assert [(message["role"], message["content"]) for message in payload["messages"]] == [
        ("user", "first question"), ("assistant", "first answer")]


def test_gateway_exports_the_complete_deterministic_conversation(monkeypatch, tmp_path):
    from fastapi import HTTPException
    from li.conversations import ConversationStore
    from server import gateway

    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("Export me")
    store.append_message(conversation.id, "user", "kept verbatim", None)
    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")

    response = asyncio.run(gateway.export_conversation(conversation.id))

    payload = json.loads(response.body)
    assert payload["conversation"]["id"] == conversation.id
    assert payload["messages"][0]["content"] == "kept verbatim"
    assert any(getattr(route, "path", None) == "/v1/conversations/{conversation_id}/export"
               for route in gateway.app.routes)
    client = _authenticated_client(monkeypatch, tmp_path, gateway)
    unauthorized = TestClient(gateway.app, raise_server_exceptions=False,
                              headers={"host": "127.0.0.1:8077"})
    assert unauthorized.get(f"/v1/conversations/{conversation.id}/export").status_code == 401
    over_http = client.get(f"/v1/conversations/{conversation.id}/export")
    assert over_http.status_code == 200
    assert over_http.json()["messages"][0]["content"] == "kept verbatim"
    with pytest.raises(HTTPException) as missing:
        asyncio.run(gateway.export_conversation("missing"))
    assert missing.value.status_code == 404


def test_gateway_organizes_conversations_and_returns_paginated_active_results(monkeypatch, tmp_path):
    from fastapi import HTTPException
    from server import gateway

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    first = json.loads(asyncio.run(gateway.create_conversation(_Request({"title": "First"}))).body)["conversation"]
    second = json.loads(asyncio.run(gateway.create_conversation(_Request({"title": "Second"}))).body)["conversation"]

    renamed = asyncio.run(gateway.update_conversation(first["id"], _Request({"title": "  Renamed  "})))
    pinned = asyncio.run(gateway.pin_conversation(first["id"], _Request({"pinned": True})))
    archived = asyncio.run(gateway.archive_conversation(second["id"], _Request({"archived": True})))
    listed = asyncio.run(gateway.list_conversations(q="rename", archived=False, limit=1, offset=0))

    assert json.loads(renamed.body)["conversation"]["title"] == "Renamed"
    assert json.loads(pinned.body)["conversation"]["pinned"] is True
    assert json.loads(archived.body)["conversation"]["archived_at"] is not None
    assert listed["pagination"] == {"q": "rename", "archived": False, "limit": 1, "offset": 0}
    assert [item["id"] for item in listed["data"]] == [first["id"]]

    with pytest.raises(HTTPException) as missing:
        asyncio.run(gateway.update_conversation("missing", _Request({"title": "Nope"})))
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException) as invalid:
        asyncio.run(gateway.pin_conversation(first["id"], _Request({"pinned": "yes"})))
    assert invalid.value.status_code == 422


@pytest.mark.parametrize(("method", "path"), [
    ("POST", "/v1/conversations"),
    ("PATCH", "/v1/conversations/missing"),
    ("POST", "/v1/conversations/missing/archive"),
    ("POST", "/v1/conversations/missing/pin"),
])
def test_conversation_mutations_map_malformed_json_to_422(monkeypatch, tmp_path, method, path):
    """Malformed request bytes must not escape FastAPI as JSONDecodeError/500."""
    from server import gateway

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    client = _authenticated_client(monkeypatch, tmp_path, gateway)

    response = client.request(method, path, content=b'{"unterminated"',
                              headers={"content-type": "application/json"})

    assert response.status_code == 422
    assert response.json()["detail"] == "request body must be valid JSON object"


@pytest.mark.parametrize(("method", "path"), [
    ("POST", "/v1/conversations"),
    ("PATCH", "/v1/conversations/missing"),
    ("POST", "/v1/conversations/missing/archive"),
    ("POST", "/v1/conversations/missing/pin"),
])
def test_conversation_mutations_reject_non_object_json(monkeypatch, tmp_path, method, path):
    from server import gateway

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    client = _authenticated_client(monkeypatch, tmp_path, gateway)

    response = client.request(method, path, json=[])

    assert response.status_code == 422
    assert response.json()["detail"] == "request body must be a JSON object"


def test_conversation_mutation_api_maps_missing_and_invalid_values(monkeypatch, tmp_path):
    from server import gateway

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    client = _authenticated_client(monkeypatch, tmp_path, gateway)
    conversation = client.post("/v1/conversations", json={"title": "API validation"}).json()["conversation"]

    assert client.patch("/v1/conversations/missing", json={"title": "Nope"}).status_code == 404
    assert client.post("/v1/conversations/missing/archive", json={"archived": True}).status_code == 404
    assert client.post("/v1/conversations/missing/pin", json={"pinned": True}).status_code == 404
    assert client.post("/v1/conversations", json={"title": 4}).status_code == 422
    assert client.patch(f"/v1/conversations/{conversation['id']}", json={"title": 4}).status_code == 422
    assert client.post(f"/v1/conversations/{conversation['id']}/archive", json={"archived": 1}).status_code == 422
    assert client.post(f"/v1/conversations/{conversation['id']}/pin", json={"pinned": 1}).status_code == 422


def test_gateway_model_set_stop_is_non_force_and_reports_the_exact_release(monkeypatch):
    from server import gateway

    calls = []

    import li.cli as cli
    monkeypatch.setattr(cli, "cmd_kill", lambda args: calls.append(args.force) or 0)

    response = asyncio.run(gateway.stop_local_inference(_Request({})))

    assert calls == [False]
    assert json.loads(response.body) == {"stopped": [], "scope": "all_local_models"}


def test_gateway_local_retrieval_search_is_bounded_and_reports_provenance(monkeypatch, tmp_path):
    from server import gateway

    class Retriever:
        def search(self, query, limit):
            assert (query, limit) == ("durable decision", 3)
            return [type("Hit", (), {"path": "E:\\project\\answer.md", "line_start": 4,
                    "line_end": 8, "excerpt": "durable decision", "content_hash": "sha256:abc",
                    "generation": "2026-09-03T00:00:00Z"})()]

    monkeypatch.setattr(gateway, "_local_retriever", lambda: Retriever())
    response = asyncio.run(gateway.search_local_retrieval(_Request({"query": "durable decision", "limit": 3})))

    assert json.loads(response.body) == {"data": [{"path": "E:\\project\\answer.md", "line_start": 4,
        "line_end": 8, "excerpt": "durable decision", "content_hash": "sha256:abc",
        "generation": "2026-09-03T00:00:00Z"}]}


def test_gateway_retrieval_refresh_uses_a_bounded_5k_default_slice(monkeypatch):
    from li import local_retrieval
    from server import gateway

    captured = {}

    class Retriever:
        def refresh(self, catalog, *, offset, max_paths):
            captured.update({"catalog": catalog, "offset": offset, "max_paths": max_paths})
            return type("Receipt", (), {"indexed": 7, "denied": 2,
                    "generation": "fresh", "next_offset": 5000})()

    monkeypatch.setattr(gateway, "_local_retriever", lambda: Retriever())
    monkeypatch.setattr(local_retrieval.ManifestCatalog, "from_drive_notes",
                        classmethod(lambda _cls, *args, **kwargs: "catalog"))

    response = asyncio.run(gateway.refresh_local_retrieval(_Request({"offset": 0})))

    assert captured == {"catalog": "catalog", "offset": 0, "max_paths": 5000}
    assert json.loads(response.body)["next_offset"] == 5000


def test_gateway_serializes_concurrent_manifest_refreshes(monkeypatch):
    from li import local_retrieval
    from server import gateway

    active = peak = 0

    class Retriever:
        def refresh(self, catalog, *, offset, max_paths):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            time.sleep(0.03)
            active -= 1
            return type("Receipt", (), {"indexed": 1, "denied": 0,
                    "generation": "fresh", "next_offset": offset + max_paths})()

    monkeypatch.setattr(gateway, "_local_retriever", lambda: Retriever())
    monkeypatch.setattr(local_retrieval.ManifestCatalog, "from_drive_notes",
                        classmethod(lambda _cls, *args, **kwargs: "catalog"))

    async def refresh_both():
        return await asyncio.gather(
            gateway.refresh_local_retrieval(_Request({"offset": 0})),
            gateway.refresh_local_retrieval(_Request({"offset": 5000})),
        )

    asyncio.run(refresh_both())
    assert peak == 1


def test_gateway_reuses_the_manifest_catalog_until_its_path_list_changes(tmp_path, monkeypatch):
    from server import gateway

    note = tmp_path / ".MANIFEST.md"
    path_list = tmp_path / ".MANIFEST.paths.txt"
    note.write_text("**Generated:** 2026-09-03 00:00:00 local\n", encoding="utf-8")
    path_list.write_text("E:\\one.md\n", encoding="utf-8")
    calls = []

    def build_catalog(notes, *, now, max_age_days):
        calls.append(tuple(notes))
        return object()

    monkeypatch.setattr(gateway, "LOCAL_MANIFEST_NOTES", (note,))
    monkeypatch.setattr(gateway.ManifestCatalog, "from_drive_notes", build_catalog)
    gateway._LOCAL_RETRIEVAL_CATALOG_CACHE = None

    first = gateway._cached_manifest_catalog()
    second = gateway._cached_manifest_catalog()
    path_list.write_text("E:\\one.md\nE:\\two.md\n", encoding="utf-8")
    third = gateway._cached_manifest_catalog()

    assert first is second
    assert third is not first
    assert len(calls) == 2
