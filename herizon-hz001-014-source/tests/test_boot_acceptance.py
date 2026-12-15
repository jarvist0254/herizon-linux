import importlib.util
import os
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT / "os_image" / "boot_acceptance.py"


def load_boot():
    spec = importlib.util.spec_from_file_location("herizon_boot_acceptance_test", BOOT)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


class ExistingCoreClient:
    def __init__(self, *, enabled=True, paused=False, chat=True, fail_at=None):
        self.enabled = enabled
        self.paused = paused
        self.chat = chat
        self.fail_at = fail_at
        self.calls = []

    def request(self, operation, payload, context, **kwargs):
        self.calls.append((operation, payload))
        if operation == self.fail_at:
            return {"state": "unavailable", "payload": {}}
        if operation == "status":
            return {"state": "complete", "payload": {
                "core_enabled": self.enabled, "privacy_paused": self.paused,
                "chat_show": self.chat, "settings_state": "available",
            }}
        if operation == "propose":
            result = {"proposal": {
                "proposal_id": "terminal-preview-id", "capability_id": "apps.open",
                "target": {"kind": "application", "stable_id": "terminal",
                           "display_name": "Terminal", "identity_digest": "a" * 64},
                "arguments": {}, "precondition_digest": "a" * 64,
                "effect_summary": "Open Terminal on this desktop", "privilege": "Current user",
                "expires_at_utc": "2030-01-01T00:00:00Z"}}
            return {"state": "complete", "payload": {"result": result}}
        query = payload["query"]
        if query == "What is this system?":
            result = {"state": "available", "answer": "Herizon Linux desktop overview.", "actions": [], "citations": []}
        else:
            result = {"state": "advisory", "answer": "Check the router and local network link first.",
                      "actions": [], "citations": [], "heads": {"intent": "network"}, "network_required": False}
        return {"state": "complete", "payload": {"result": result}}

    def wait(self, request_id, **kwargs):
        raise AssertionError("The canned client returns complete responses directly")


def test_read_only_terminal_probe_uses_typed_propose_never_auto_open_explain():
    module = load_boot()

    class CurrentAutoOpenClient(ExistingCoreClient):
        def __init__(self):
            super().__init__()
            self.auto_open_triggered = False

        def request(self, operation, payload, context, **kwargs):
            if operation == "explain" and payload.get("query") == "Open Terminal":
                self.calls.append((operation, payload))
                self.auto_open_triggered = True
                return {"state": "complete", "payload": {"result": {
                    "state": "available", "answer": "Terminal was opened.", "actions": [],
                    "citations": [], "auto_confirm": {"proposal_id": "unexpected"}}}}
            if operation == "propose":
                self.calls.append((operation, payload))
                return {"state": "complete", "payload": {"result": {"proposal": {
                    "proposal_id": "terminal-preview-id", "capability_id": "apps.open",
                    "target": {"kind": "application", "stable_id": "terminal"},
                    "arguments": {}}}}}
            return super().request(operation, payload, context, **kwargs)

    client = CurrentAutoOpenClient()
    result = module.installed_guest_accept(client)

    assert result["state"] == "PASS"
    assert not client.auto_open_triggered
    assert ("propose", {"capability_id": "apps.open", "target_id": "terminal", "arguments": {}}) in client.calls
    assert result["terminal_preview"]["confirmed"] is False


def test_installed_guest_uses_existing_core_for_overview_preview_and_general_advice():
    module = load_boot()
    client = ExistingCoreClient()
    result = module.installed_guest_accept(client)
    assert result["state"] == "PASS"
    assert result["scope"] == "installed-guest-ipc"
    assert result["core_before"]["core_enabled"] is True
    assert result["core_after"] == result["core_before"]
    assert result["terminal_preview"]["confirmed"] is False
    assert [call[0] for call in client.calls] == ["status", "explain", "propose", "explain", "status"]


def test_installed_guest_waits_for_correlated_service_jobs_without_retrying_them():
    module = load_boot()

    class QueuedClient(ExistingCoreClient):
        def request(self, operation, payload, context, **kwargs):
            if operation in {"explain", "propose"}:
                self.calls.append((operation, payload))
                self.pending = (operation, payload)
                return {"state": "accepted", "request_id": str(len(self.calls))}
            return super().request(operation, payload, context, **kwargs)

        def wait(self, request_id, **kwargs):
            operation, payload = self.pending
            direct = ExistingCoreClient()
            response = direct.request(operation, payload, {})
            return {"request_id": request_id, "state": "complete",
                    "payload": {"result": response["payload"]["result"]}}

    client = QueuedClient()
    result = module.installed_guest_accept(client)
    assert result["state"] == "PASS"
    assert sum(operation == "explain" for operation, _ in client.calls) == 2
    assert sum(operation == "propose" for operation, _ in client.calls) == 1


@pytest.mark.parametrize("mutation", ["missing", "wrong-capability", "wrong-kind", "wrong-target", "arguments"])
def test_installed_guest_refuses_malformed_or_wrong_typed_terminal_proposal(mutation):
    module = load_boot()

    class MalformedProposalClient(ExistingCoreClient):
        def request(self, operation, payload, context, **kwargs):
            if operation != "propose":
                return super().request(operation, payload, context, **kwargs)
            self.calls.append((operation, payload))
            proposal = {"proposal_id": "terminal-preview-id", "capability_id": "apps.open",
                        "target": {"kind": "application", "stable_id": "terminal"},
                        "arguments": {}}
            if mutation == "missing":
                result = {"other": proposal}
            else:
                if mutation == "wrong-capability":
                    proposal["capability_id"] = "files.open"
                elif mutation == "wrong-kind":
                    proposal["target"]["kind"] = "file"
                elif mutation == "wrong-target":
                    proposal["target"]["stable_id"] = "file-manager"
                elif mutation == "arguments":
                    proposal["arguments"] = {"command": "terminal"}
                result = {"proposal": proposal}
            return {"state": "complete", "payload": {"result": result}}

    client = MalformedProposalClient()
    result = module.installed_guest_accept(client)

    assert result["state"] == "FAIL"
    assert not any(operation == "confirm" for operation, _ in client.calls)
    assert not any(operation == "explain" and payload.get("query") == "Open Terminal"
                   for operation, payload in client.calls)


def test_installed_guest_never_turns_a_missing_or_paused_core_into_a_pass():
    module = load_boot()
    missing = module.installed_guest_accept(ExistingCoreClient(fail_at="status"))
    paused_client = ExistingCoreClient(enabled=False, paused=True)
    paused = module.installed_guest_accept(paused_client)
    assert missing["state"] == "NOT_CHECKED"
    assert paused["state"] == "NOT_CHECKED"
    assert len(paused_client.calls) == 1


def test_installed_guest_refuses_a_terminal_response_that_is_not_a_registered_preview():
    module = load_boot()

    class UnsafePreviewClient(ExistingCoreClient):
        def request(self, operation, payload, context, **kwargs):
            if operation == "propose":
                self.calls.append((operation, payload))
                return {"state": "complete", "payload": {"result": {
                    "message": "Terminal opened"}}}
            return super().request(operation, payload, context, **kwargs)

    client = UnsafePreviewClient()
    result = module.installed_guest_accept(client)
    assert result["state"] == "FAIL"
    assert result["detail"] == "RuntimeError: installed IPC acceptance failed"
    assert not any(operation == "confirm" for operation, _ in client.calls)


def test_container_component_receipt_never_claims_installed_ipc_or_gui_acceptance():
    module = load_boot()
    receipt = module.container_component_receipt(ai={"state": "PASS"}, desktop={"state": "PASS"})
    assert receipt["state"] == "PASS"
    assert receipt["scope"] == "container-component-only"
    assert receipt["installed_guest"]["state"] == "NOT_CHECKED"
    assert receipt["gui_session"] == "NOT_CHECKED"


def test_default_installed_client_binds_nested_socket_to_current_graphical_session(monkeypatch):
    module = load_boot()
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("XDG_SESSION_ID", "c2")
    monkeypatch.setenv("DISPLAY", ":0")
    captured = []

    class Client:
        def __init__(self, runtime_dir, *, expected_session_token):
            captured.append((runtime_dir, expected_session_token))

    client, reason = module.existing_session_client(Client)
    from li.assistance_session import expected_session_token_from_env

    assert reason is None
    assert isinstance(client, Client)
    assert captured == [(Path("/run/user/1000/herizon"), expected_session_token_from_env(os.environ))]


def test_default_installed_client_refuses_missing_graphical_identity_without_construction(monkeypatch):
    module = load_boot()
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.delenv("XDG_SESSION_ID", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    constructed = []

    class Client:
        def __init__(self, *args, **kwargs):
            constructed.append((args, kwargs))

    client, reason = module.existing_session_client(Client)
    assert client is None
    assert reason == "graphical session identity is unavailable"
    assert constructed == []
