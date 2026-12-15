"""Attachment endpoints expose local metadata, never filesystem paths."""
from __future__ import annotations

import base64

from fastapi.testclient import TestClient


def _client(monkeypatch, tmp_path):
    from server import gateway
    from server.local_auth import LocalAuth

    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", tmp_path / "conversations.sqlite3")
    monkeypatch.setattr(gateway, "ATTACHMENTS_ROOT", tmp_path / "attachments")
    token = "A" * 43
    token_path = tmp_path / "test-gateway.token"
    token_path.write_text(token, encoding="ascii")
    monkeypatch.setattr(gateway, "AUTH", LocalAuth(token_path))
    return TestClient(gateway.app, raise_server_exceptions=False,
                      headers={"host": "127.0.0.1:8077", "authorization": f"Bearer {token}"})


def test_attachment_routes_create_read_and_delete_a_draft(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    conversation = client.post("/v1/conversations", json={"title": "attachment API"}).json()["conversation"]
    payload = {"name": "note.txt", "mime_type": "text/plain",
               "data_base64": base64.b64encode(b"hello").decode("ascii")}

    created = client.post(f"/v1/conversations/{conversation['id']}/attachments", json=payload)

    assert created.status_code == 200
    attachment = created.json()["attachment"]
    assert "absolute_path" not in attachment
    assert attachment["relative_path"].startswith("blobs/")
    fetched = client.get(f"/v1/attachments/{attachment['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["attachment"] == attachment
    assert client.delete(f"/v1/attachments/{attachment['id']}").status_code == 200
    assert client.get(f"/v1/attachments/{attachment['id']}").status_code == 404


def test_attachment_routes_map_unknown_and_invalid_payloads_to_404_or_422(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    body = {"name": "tool.exe", "mime_type": "application/x-msdownload", "data_base64": "TVo="}

    assert client.post("/v1/conversations/missing/attachments", json=body).status_code == 404
    conversation = client.post("/v1/conversations", json={"title": "attachment API"}).json()["conversation"]
    assert client.post(f"/v1/conversations/{conversation['id']}/attachments", json=body).status_code == 422
    assert client.post(f"/v1/conversations/{conversation['id']}/attachments", json=[]).status_code == 422
    assert client.get("/v1/attachments/missing").status_code == 404
    assert client.delete("/v1/attachments/missing").status_code == 404
