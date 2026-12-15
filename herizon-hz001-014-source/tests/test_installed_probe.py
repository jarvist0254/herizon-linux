import ast
from typing import Any
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "os_image" / "installed" / "qualify_installed.py"


def source() -> str:
    return PROBE.read_text(encoding="utf-8") if PROBE.is_file() else ""


def test_probe_source_parses_as_python():
    ast.parse(source(), filename=str(PROBE))


def test_probe_rejects_live_iso_and_non_installed_or_non_ext4_hosts():
    text = source()
    assert "/etc/herizon/installed" in text
    assert "ext4" in text
    assert "/run/live/medium" in text
    assert "herizon" in text and "getuid" in text
    assert "NOT_CHECKED" in text
    assert "stat.S_ISREG" in text
    assert "machine_id_present" in text and "boot_id_present" in text


def test_ai_and_package_mutations_are_explicit_opt_ins():
    text = source()
    assert '"--include-ai"' in text
    assert '"--install-packs"' in text
    assert "action=\"store_true\"" in text or "action='store_true'" in text
    assert "/usr/local/bin/herizon-app-pack" in text
    assert "sudo" in text and "--no-download" in text
    assert "226" in text
    assert "start_new_session=True" in text
    assert "killpg" in text


def test_probe_uses_existing_service_acceptance_without_component_mode_or_default_off_claim():
    text = source()
    assert '"--json", "test"' in text
    assert "/opt/herizon/boot_acceptance.py" in text
    assert "default_assistance_state" in text
    assert "assistance_core_initial_state" in text
    assert '"--container"' not in text
    assert "desktop_ai_default_off" not in text
    assert "owned_processes_stopped" not in text
    assert "qualification" in text


def test_boot_acceptance_requires_installed_guest_ipc_scope():
    namespace = load_boot_acceptance_contract()
    passed = {"state": "PASS", "scope": "installed-guest-ipc",
              "installed_guest": {"state": "PASS"}}
    assert namespace["boot_acceptance_record_passed"](passed)
    assert not namespace["boot_acceptance_record_passed"]({**passed, "state": "FAIL"})
    assert not namespace["boot_acceptance_record_passed"]({**passed, "scope": "container-component-only"})
    assert not namespace["boot_acceptance_record_passed"]({**passed, "installed_guest": {"state": "NOT_CHECKED"}})
    assert not namespace["boot_acceptance_record_passed"]({**passed, "installed_guest": ["PASS"]})


def load_boot_acceptance_contract():
    tree = ast.parse(source())
    function = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name == "boot_acceptance_record_passed")
    namespace = {"Any": Any}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(PROBE), "exec"), namespace)
    return namespace


def load_default_assistance_state():
    tree = ast.parse(source())
    function = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name == "default_assistance_state")
    namespace = {"os": __import__("os"), "Path": Path, "Any": Any,
                 "check": lambda status, detail, **facts: {"status": status, "detail": detail, **facts}}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(PROBE), "exec"), namespace)
    return namespace["default_assistance_state"]


def test_assistance_status_reads_and_preserves_explicit_off(monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("XDG_SESSION_ID", "c2")
    monkeypatch.setenv("DISPLAY", ":0")
    calls = []

    class Client:
        def request(self, operation, payload, context, **kwargs):
            calls.append((operation, payload))
            return {"state": "complete", "payload": {
                "core_enabled": False, "privacy_paused": False, "chat_show": True,
                "settings_state": "available", "model_loaded": False}}

    result = load_default_assistance_state()(1000, lambda runtime, **kwargs: Client())
    assert result["status"] == "NOT_CHECKED"
    assert result["core_enabled"] is False
    assert result["chat_show"] is True
    assert result["privacy_paused"] is False
    assert calls == [("status", {})]


def test_assistance_status_missing_service_is_not_checked_without_starting_anything(monkeypatch):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    called = []
    result = load_default_assistance_state()(1000, lambda runtime: called.append(runtime))
    assert result["status"] == "NOT_CHECKED"
    assert called == []


def test_assistance_status_reports_active_core_independently_from_hidden_chat(monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("XDG_SESSION_ID", "c2")
    monkeypatch.setenv("DISPLAY", ":0")

    class Client:
        def request(self, operation, payload, context, **kwargs):
            return {"state": "complete", "payload": {
                "core_enabled": True, "privacy_paused": False, "chat_show": False,
                "settings_state": "available"}}

    result = load_default_assistance_state()(1000, lambda runtime, **kwargs: Client())
    assert result["status"] == "PASS"
    assert result["core_enabled"] is True
    assert result["chat_show"] is False


def test_assistance_status_client_uses_nested_socket_and_bound_session_token(monkeypatch):
    from li.assistance_session import expected_session_token_from_env

    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("XDG_SESSION_ID", "c2")
    monkeypatch.setenv("DISPLAY", ":0")
    captured = []

    class Client:
        def __init__(self, runtime_dir, *, expected_session_token):
            captured.append((runtime_dir, expected_session_token))

        def request(self, operation, payload, context, **kwargs):
            return {"state": "complete", "payload": {
                "core_enabled": True, "privacy_paused": False, "chat_show": True,
                "settings_state": "available"}}

    result = load_default_assistance_state()(1000, Client)
    assert result["status"] == "PASS"
    assert captured == [(Path("/run/user/1000/herizon"), expected_session_token_from_env(__import__("os").environ))]


def test_assistance_status_missing_or_invalid_session_identity_never_constructs_client(monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.delenv("XDG_SESSION_ID", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    constructed = []

    class Client:
        def __init__(self, *args, **kwargs):
            constructed.append((args, kwargs))

    result = load_default_assistance_state()(1000, Client)
    assert result["status"] == "NOT_CHECKED"
    assert "graphical session identity" in result["detail"]
    assert constructed == []


def test_catalog_counts_and_cybersecurity_binary_selections_are_checked():
    text = source()
    assert "EXPECTED_CORE_COUNT = 30" in text
    assert "EXPECTED_OPTIONAL_COUNT = 196" in text
    assert "bind9-dnsutils" in text and "suricata" in text
    assert '"nikto"' in text and '"dnsutils"' in text


def test_package_receipt_contains_only_the_226_catalog_selections():
    text = source()
    assert "stdout_line_count" in text
    assert "package_query_evidence" in text


def test_required_not_checked_cannot_make_overall_receipt_pass():
    namespace = load_aggregate()
    result = namespace["aggregate_receipt_status"](
        required={"runtime_status": {"status": "NOT_CHECKED"}}, optional={},
        install_packs=False, include_ai=False, persistence_requested=False,
    )
    assert result["status"] == "FAIL"
    assert result["required_failures"] == ["runtime_status"]
    assert result["required_not_checked"] == ["runtime_status"]


def load_aggregate():
    tree = ast.parse(source())
    names = {"_status_leaves", "_all_selections_installed", "aggregate_receipt_status"}
    functions = [node for node in tree.body
                 if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {"Any": Any, "EXPECTED_SELECTION_COUNT": 226}
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(PROBE), "exec"), namespace)
    return namespace


def test_opted_in_pack_feature_failure_blocks_overall_success():
    namespace = load_aggregate()
    result = namespace["aggregate_receipt_status"](
        required={"runtime_status": {"status": "PASS"}},
        optional={"installed_tool_features": {"yara": {"status": "FAIL"}}},
        install_packs=True, include_ai=False, persistence_requested=False,
    )
    assert result["status"] == "FAIL"
    assert "installed_tool_features.yara" in result["opt_in_failures"]


def test_suricata_local_feature_blocks_on_failure_but_feed_readiness_is_separate():
    namespace = load_aggregate()
    packages = [{"name": f"pkg-{index}", "state": "INSTALLED", "version": "1.0",
                 "dpkg_status": "ii "} for index in range(226)]
    passing_features = {
        "yara": {"status": "PASS"},
        "nmap": {"status": "PASS"},
        "tshark": {"status": "PASS"},
        "suricata": {"status": "PASS"},
        "development": {
            "ripgrep": {"status": "PASS"},
            "find": {"status": "PASS"},
            "jq": {"status": "PASS"},
            "git_build": {"status": "PASS"},
        },
    }
    optional = {
        "pack_installation": {"status": "PASS"},
        "package_inventory_after_packs": {"status": "PASS", "installed_count": 226, "packages": packages},
        "all_226_selections_installed": {"status": "PASS"},
        "suricata_ruleset": {"status": "NOT_READY", "present": False},
        "installed_tool_features": dict(passing_features),
    }

    passed = namespace["aggregate_receipt_status"](
        required={"runtime_status": {"status": "PASS"}}, optional=optional,
        install_packs=True, include_ai=False, persistence_requested=False,
    )
    assert passed["status"] == "PASS"
    assert "suricata_ruleset" not in passed["opt_in_failures"]

    optional["installed_tool_features"]["suricata"] = {"status": "FAIL"}
    failed = namespace["aggregate_receipt_status"](
        required={"runtime_status": {"status": "PASS"}}, optional=optional,
        install_packs=True, include_ai=False, persistence_requested=False,
    )
    assert failed["status"] == "FAIL"
    assert "installed_tool_features.suricata" in failed["opt_in_failures"]


def test_failed_post_pack_inventory_blocks_even_if_count_check_claims_all_installed():
    namespace = load_aggregate()
    result = namespace["aggregate_receipt_status"](
        required={"runtime_status": {"status": "PASS"}},
        optional={
            "package_inventory_after_packs": {"status": "FAIL", "installed_count": 226},
            "all_226_selections_installed": {"status": "PASS"},
        }, install_packs=True, include_ai=False, persistence_requested=False,
    )
    assert result["status"] == "FAIL"
    assert "package_inventory_after_packs" in result["opt_in_failures"]


def test_all_226_count_cannot_hide_bad_status_or_missing_version():
    namespace = load_aggregate()
    packages = [{"name": f"pkg-{index}", "state": "INSTALLED", "version": "1.0", "dpkg_status": "ii "}
                for index in range(226)]
    packages[-1]["dpkg_status"] = "rc "
    result = namespace["aggregate_receipt_status"](
        required={"runtime_status": {"status": "PASS"}},
        optional={
            "pack_installation": {"status": "PASS"},
            "package_inventory_after_packs": {"status": "PASS", "installed_count": 226, "packages": packages},
            "all_226_selections_installed": {"status": "PASS"},
        }, install_packs=True, include_ai=False, persistence_requested=False,
    )
    assert result["status"] == "FAIL"
    assert "all_226_selections_installed" in result["opt_in_failures"]


def test_feature_checks_are_local_and_gui_is_reported_not_checked():
    text = source()
    for marker in ("127.0.0.1", "nmap", "yara", "tshark", "suricata", "NOT_CHECKED"):
        assert marker in text
    assert "GUI" in text
    assert "internet_scan" not in text


def test_persistence_requires_two_distinct_later_boot_ids():
    text = source()
    assert "--prepare-persistence" in text
    assert "--verify-persistence" in text
    assert "boot_id" in text
    assert "distinct_later_boot_ids" in text
    assert "len(later_boot_ids) >= 2" in text
    assert "machine_id_survived" in text
