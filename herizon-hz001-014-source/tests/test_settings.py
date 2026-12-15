"""Atomic desktop client settings contracts."""
from __future__ import annotations

import json
import threading

import pytest


def test_new_settings_default_to_qwen38_when_it_is_available(tmp_path):
    """A fresh or repaired client must honor the operator-selected Qwen 3.8 default."""
    from server.settings import SettingsStore

    store = SettingsStore(tmp_path / "settings.json", retrieval_root=tmp_path)
    settings = store.read(available_routes={"farm/auto", "farm/current:qwen38-q2-16k"})

    assert settings["default_model"] == "farm/current:qwen38-q2-16k"
    assert settings["default_context"] == 16384


def _store(tmp_path):
    from server.settings import SettingsStore
    return SettingsStore(tmp_path / "client_settings.json", retrieval_root=tmp_path / "retrieval")


def test_settings_defaults_partial_merge_and_atomic_replace(tmp_path):
    store = _store(tmp_path)

    defaults = store.read()
    assert defaults["theme"] == "system"
    assert defaults["default_model"] == "farm/current:qwen38-q2-16k"
    assert defaults["default_context"] == 16384
    assert defaults["retrieval"] == {"enabled": False, "root": "."}

    updated = store.patch({"theme": "dark", "temperature": 0.7}, available_routes={"farm/auto"})
    assert updated["theme"] == "dark"
    assert updated["temperature"] == 0.7
    assert updated["default_model"] == "farm/auto"
    assert json.loads((tmp_path / "client_settings.json").read_text(encoding="utf-8")) == updated
    assert list(tmp_path.glob(".client_settings.*.tmp")) == []


@pytest.mark.parametrize("patch", [
    {"unknown": True}, {"theme": "neon"}, {"default_context": 0},
    {"temperature": 3}, {"notifications": "yes"},
    {"default_model": "farm/missing"},
    {"retrieval": {"enabled": True, "root": "../escape"}},
    {"retrieval": {"enabled": "true", "root": "."}},
])
def test_settings_rejects_invalid_or_unavailable_values_without_writing(tmp_path, patch):
    store = _store(tmp_path)

    with pytest.raises(ValueError):
        store.patch(patch, available_routes={"farm/auto"})

    assert not (tmp_path / "client_settings.json").exists()


def test_settings_recovers_from_corrupt_file_and_concurrent_reads_never_observe_partial_json(tmp_path):
    path = tmp_path / "client_settings.json"
    path.write_text("{broken", encoding="utf-8")
    store = _store(tmp_path)
    assert store.read()["theme"] == "system"
    store.patch({"theme": "dark"}, available_routes={"farm/auto"})

    failures: list[BaseException] = []
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            try:
                assert store.read()["theme"] in {"dark", "light"}
            except BaseException as exc:  # retain cross-thread assertion failures
                failures.append(exc)
                stop.set()

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        for theme in ("dark", "light") * 20:
            store.patch({"theme": theme}, available_routes={"farm/auto"})
    finally:
        stop.set()
        thread.join(timeout=1)

    assert failures == []


def test_settings_repairs_saved_unavailable_default_atomically_before_partial_patch(tmp_path):
    store = _store(tmp_path)
    stale = store.patch({"theme": "dark"}, available_routes={"farm/auto"})
    stale["default_model"] = "farm/stale"
    (tmp_path / "client_settings.json").write_text(json.dumps(stale), encoding="utf-8")

    repaired = store.read(available_routes={"farm/auto", "ollama:available"})
    assert repaired["default_model"] == "farm/auto"
    assert json.loads((tmp_path / "client_settings.json").read_text(encoding="utf-8"))["default_model"] == "farm/auto"

    updated = store.patch({"theme": "light"}, available_routes={"farm/auto", "ollama:available"})
    assert updated["theme"] == "light"
    assert updated["default_model"] == "farm/auto"


def test_settings_uses_deterministic_available_route_or_fails_when_none_exist(tmp_path):
    store = _store(tmp_path)
    stale = store.patch({"theme": "dark"}, available_routes={"farm/auto"})
    stale["default_model"] = "farm/stale"
    (tmp_path / "client_settings.json").write_text(json.dumps(stale), encoding="utf-8")

    assert store.read(available_routes={"ollama:z", "ollama:a"})["default_model"] == "ollama:a"
    stale["default_model"] = "farm/stale"
    (tmp_path / "client_settings.json").write_text(json.dumps(stale), encoding="utf-8")
    with pytest.raises(ValueError, match="no available models"):
        store.read(available_routes=set())


def test_settings_route_requires_task4_bearer_and_refuses_unavailable_model(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from server import gateway
    from server.local_auth import LocalAuth
    from server.settings import SettingsStore

    token = tmp_path / "gateway.token"
    token.write_text("desktop-test-token", encoding="utf-8")
    monkeypatch.setattr(gateway, "AUTH", LocalAuth(token))
    monkeypatch.setattr(gateway, "SETTINGS", SettingsStore(
        tmp_path / "client_settings.json", retrieval_root=tmp_path / "retrieval"))
    monkeypatch.setattr(gateway, "_desktop_catalog", lambda: [
        {"route": "farm/auto", "available": True},
        {"route": "farm/unavailable", "available": False},
    ])
    client = TestClient(gateway.app, base_url="http://127.0.0.1:8077", raise_server_exceptions=False)

    assert client.get("/v1/settings").status_code == 401
    assert client.get("/v1/desktop/catalog").status_code == 401
    headers = {"Authorization": "Bearer desktop-test-token"}
    assert client.get("/v1/settings", headers=headers).status_code == 200
    refused = client.patch("/v1/settings", headers=headers,
                           json={"default_model": "farm/unavailable"})
    assert refused.status_code == 422
    assert client.get("/v1/settings", headers=headers).json()["default_model"] == "farm/auto"


def test_settings_routes_repair_stale_default_then_accept_unrelated_patch(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from server import gateway
    from server.local_auth import LocalAuth
    from server.settings import SettingsStore

    token = tmp_path / "gateway.token"
    token.write_text("desktop-test-token", encoding="utf-8")
    settings = SettingsStore(tmp_path / "client_settings.json", retrieval_root=tmp_path / "retrieval")
    stale = settings.patch({"theme": "dark"}, available_routes={"farm/auto"})
    stale["default_model"] = "farm/stale"
    settings.path.write_text(json.dumps(stale), encoding="utf-8")
    monkeypatch.setattr(gateway, "AUTH", LocalAuth(token))
    monkeypatch.setattr(gateway, "SETTINGS", settings)
    monkeypatch.setattr(gateway, "_desktop_catalog", lambda: [
        {"route": "ollama:available", "available": True},
        {"route": "farm/stale", "available": False},
    ])
    client = TestClient(gateway.app, base_url="http://127.0.0.1:8077", raise_server_exceptions=False)
    headers = {"Authorization": "Bearer desktop-test-token"}

    assert client.get("/v1/settings", headers=headers).json()["default_model"] == "ollama:available"
    assert client.patch("/v1/settings", headers=headers, json={"theme": "light"}).status_code == 200
    assert json.loads(settings.path.read_text(encoding="utf-8"))["default_model"] == "ollama:available"


def test_missing_or_corrupt_read_is_durably_repaired_to_auto(tmp_path):
    from server.settings import SettingsStore
    store = SettingsStore(tmp_path / "client_settings.json", retrieval_root=tmp_path)
    assert store.read(available_routes={"farm/auto"})["default_model"] == "farm/auto"
    assert json.loads(store.path.read_text(encoding="utf-8"))["default_model"] == "farm/auto"
    store.path.write_text("not-json", encoding="utf-8")
    store.read(available_routes={"farm/auto"})
    assert json.loads(store.path.read_text(encoding="utf-8"))["default_context"] == 8192


def test_replace_failure_preserves_old_paired_settings_bytes(monkeypatch, tmp_path):
    from server import settings as module
    from server.settings import SettingsStore
    store = SettingsStore(tmp_path / "client_settings.json", retrieval_root=tmp_path)
    store.patch({"default_model": "farm/auto", "default_context": 8192}, available_routes={"farm/auto", "farm/qwen"})
    before = store.path.read_bytes()
    monkeypatch.setattr(module.os, "replace", lambda *_a: (_ for _ in ()).throw(OSError("forced")))
    with pytest.raises(OSError):
        store.patch({"default_model": "farm/qwen", "default_context": 16384}, available_routes={"farm/auto", "farm/qwen"})
    assert store.path.read_bytes() == before


def test_valid_read_does_not_rewrite_existing_document(monkeypatch, tmp_path):
    store = _store(tmp_path)
    store.patch({"theme": "dark"}, available_routes={"farm/auto"})
    monkeypatch.setattr(store, "_write", lambda *_a: (_ for _ in ()).throw(AssertionError("rewrite")))
    assert store.read(available_routes={"farm/auto"})["theme"] == "dark"
