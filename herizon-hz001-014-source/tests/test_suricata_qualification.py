import ast
import json
import struct
from pathlib import Path
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "os_image" / "installed" / "qualify_installed.py"


def load_suricata_checks():
    tree = ast.parse(PROBE.read_text(encoding="utf-8"), filename=str(PROBE))
    names = {
        "_read_text", "check", "_ipv4_checksum", "_pcap_udp", "_pcap_ipv4_checksum_valid",
        "_eve_events", "_eve_has_sid", "_eve_udp_packets", "_suricata_checks",
    }
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {
        "Any": Any,
        "Path": Path,
        "json": json,
        "struct": struct,
        "SURICATA_RULES_PATH": Path("/var/lib/suricata/rules/suricata.rules"),
        "SURICATA_LOCAL_TEST_SID": 9900001,
    }
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(PROBE), "exec"), namespace)
    return namespace


def fake_suricata_runner(tmp_path: Path, fault: str = ""):
    def run(argv: list[str], *, timeout: int = 180) -> dict[str, Any]:
        assert timeout == 180
        assert argv[0] == "/usr/bin/suricata"
        assert argv[argv.index("--set") + 1] == "unix-command.enabled=no"
        assert argv[argv.index("--set", argv.index("--set") + 1) + 1].startswith(
            "detect.sgh-mpm-caching-path="
        )
        cache_path = Path(argv[argv.index("--set", argv.index("--set") + 1) + 1].split("=", 1)[1])
        assert cache_path.is_dir()
        assert str(cache_path).startswith(str(tmp_path / "suricata-local-fixtures"))
        assert str(cache_path) != "/var/lib/suricata/cache/hs"
        assert "--unix-socket" not in argv
        if "-T" in argv:
            assert "--init-errors-fatal" in argv
            assert "-c" in argv and "-S" in argv and "-l" in argv
            rules = Path(argv[argv.index("-S") + 1]).read_text(encoding="utf-8")
            if "INTENTIONALLY_INVALID_RULE_FIXTURE" in rules:
                return {
                    "argv": argv, "exit_code": 0 if fault == "malformed_rule_accepted" else 1,
                    "stdout": "invalid signature fixture", "stderr": "",
                    "duration_seconds": 0.01, "timed_out": False,
                }
            return {"argv": argv, "exit_code": 0, "stdout": "valid fixture loaded", "stderr": "",
                    "duration_seconds": 0.01, "timed_out": False}

        assert "-r" in argv and "-S" in argv and "-c" in argv and "-l" in argv
        pcap = Path(argv[argv.index("-r") + 1])
        packet = pcap.read_bytes()
        if pcap.name == "suricata-positive.pcap":
            assert b"HERIZON_LOCAL_PCAP_FIXTURE" in packet
        else:
            assert pcap.name == "suricata-negative.pcap"
            assert b"HERIZON_LOCAL_SAFE_FIXTURE" in packet
        log_dir = Path(argv[argv.index("-l") + 1])
        log_dir.mkdir(parents=True, exist_ok=True)
        positive_match = pcap.name == "suricata-positive.pcap"
        emit_alert = positive_match and fault != "positive_sid_missing" and packet_has_valid_ipv4_checksum(packet)
        if pcap.name == "suricata-negative.pcap" and fault == "safe_false_positive":
            emit_alert = True
        if pcap.name == "suricata-negative.pcap" and fault == "negative_eve_missing":
            return {"argv": argv, "exit_code": 0, "stdout": "offline replay complete", "stderr": "",
                    "duration_seconds": 0.01, "timed_out": False}
        if pcap.name == "suricata-negative.pcap" and fault == "negative_eve_empty":
            (log_dir / "eve.json").write_text("", encoding="utf-8")
            return {"argv": argv, "exit_code": 0, "stdout": "offline replay complete", "stderr": "",
                    "duration_seconds": 0.01, "timed_out": False}
        if pcap.name == "suricata-negative.pcap" and fault == "negative_eve_malformed":
            (log_dir / "eve.json").write_text("not-json\n", encoding="utf-8")
            return {"argv": argv, "exit_code": 0, "stdout": "offline replay complete", "stderr": "",
                    "duration_seconds": 0.01, "timed_out": False}
        udp_packets = 1 if packet_has_valid_ipv4_checksum(packet) else 0
        if pcap.name == "suricata-negative.pcap" and fault == "negative_eve_no_packet_count":
            udp_packets = 0
        events = [{"event_type": "stats", "stats": {"decoder": {"udp": udp_packets}}}]
        if emit_alert:
            events.append({"event_type": "alert", "alert": {"signature_id": 9900001,
                                                               "signature": "Herizon local test"}})
        (log_dir / "eve.json").write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
        return {"argv": argv, "exit_code": 0, "stdout": "offline replay complete", "stderr": "",
                "duration_seconds": 0.01, "timed_out": False}

    return run


def run_suricata_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str = ""):
    namespace = load_suricata_checks()
    production_rules = tmp_path / "production-rules" / "suricata.rules"
    monkeypatch.setitem(namespace, "SURICATA_RULES_PATH", production_rules)
    config = tmp_path / "suricata.yaml"
    config.write_text("# existing system configuration fixture\n", encoding="utf-8")
    local, ruleset = namespace["_suricata_checks"](
        "/usr/bin/suricata", config, tmp_path, runner=fake_suricata_runner(tmp_path, fault),
    )
    return local, ruleset


def packet_has_valid_ipv4_checksum(pcap: bytes) -> bool:
    frame_offset = 24 + 16
    ip_offset = frame_offset + 14
    if len(pcap) < ip_offset + 20 or pcap[frame_offset + 12:frame_offset + 14] != b"\x08\x00":
        return False
    first = pcap[ip_offset]
    header_length = (first & 0x0F) * 4
    if first >> 4 != 4 or header_length < 20 or len(pcap) < ip_offset + header_length:
        return False
    words = struct.unpack(f"!{header_length // 2}H", pcap[ip_offset:ip_offset + header_length])
    total = sum(words)
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return total == 0xFFFF


def test_suricata_local_engine_checks_detection_while_absent_feed_stays_not_ready(tmp_path, monkeypatch):
    local, ruleset = run_suricata_check(tmp_path, monkeypatch)

    assert local["status"] == "PASS"
    assert local["positive_expected_sid"] == 9900001
    assert local["negative_expected_sid_absent"] is True
    assert ruleset["status"] == "NOT_READY"
    assert ruleset["present"] is False


def test_suricata_fails_if_malformed_rule_is_accepted(tmp_path, monkeypatch):
    local, _ = run_suricata_check(tmp_path, monkeypatch, "malformed_rule_accepted")

    assert local["status"] == "FAIL"
    assert local["controls"]["invalid_rule_rejected"] is False


def test_suricata_fails_if_positive_pcap_does_not_emit_expected_sid(tmp_path, monkeypatch):
    local, _ = run_suricata_check(tmp_path, monkeypatch, "positive_sid_missing")

    assert local["status"] == "FAIL"
    assert local["controls"]["positive_expected_sid_seen"] is False


def test_suricata_fails_if_safe_pcap_emits_expected_sid(tmp_path, monkeypatch):
    local, _ = run_suricata_check(tmp_path, monkeypatch, "safe_false_positive")

    assert local["status"] == "FAIL"
    assert local["controls"]["negative_expected_sid_absent"] is False


def test_present_production_ruleset_is_not_claimed_verified(tmp_path, monkeypatch):
    namespace = load_suricata_checks()
    production_rules = tmp_path / "production-rules" / "suricata.rules"
    production_rules.parent.mkdir()
    production_rules.write_text("# arbitrary present rules\n", encoding="utf-8")
    monkeypatch.setitem(namespace, "SURICATA_RULES_PATH", production_rules)
    config = tmp_path / "suricata.yaml"
    config.write_text("# existing system configuration fixture\n", encoding="utf-8")

    _, ruleset = namespace["_suricata_checks"](
        "/usr/bin/suricata", config, tmp_path, runner=fake_suricata_runner(tmp_path),
    )

    assert ruleset["status"] == "NOT_CHECKED"
    assert ruleset["present"] is True


def test_inaccessible_production_ruleset_does_not_block_local_engine_check(tmp_path, monkeypatch):
    namespace = load_suricata_checks()

    class InaccessibleRulesPath:
        def is_file(self):
            raise PermissionError("fixture permission boundary")

        def __str__(self):
            return "/var/lib/suricata/rules/suricata.rules"

    monkeypatch.setitem(namespace, "SURICATA_RULES_PATH", InaccessibleRulesPath())
    config = tmp_path / "suricata.yaml"
    config.write_text("# existing system configuration fixture\n", encoding="utf-8")

    local, ruleset = namespace["_suricata_checks"](
        "/usr/bin/suricata", config, tmp_path, runner=fake_suricata_runner(tmp_path),
    )

    assert local["status"] == "PASS"
    assert ruleset["status"] == "NOT_CHECKED"
    assert ruleset["present"] is None
    assert ruleset["observation_error"] == "PermissionError"


@pytest.mark.parametrize("fault", [
    "negative_eve_missing", "negative_eve_empty", "negative_eve_malformed", "negative_eve_no_packet_count",
])
def test_suricata_fails_when_negative_replay_has_no_valid_eve_log(tmp_path, monkeypatch, fault):
    local, _ = run_suricata_check(tmp_path, monkeypatch, fault)

    assert local["status"] == "FAIL"
    if fault == "negative_eve_no_packet_count":
        assert local["controls"]["negative_udp_packet_processed"] is False
    else:
        assert local["controls"]["negative_eve_log_valid"] is False


def test_suricata_fixture_generator_emits_valid_ipv4_checksums(tmp_path):
    namespace = load_suricata_checks()
    pcap = tmp_path / "fixture.pcap"

    namespace["_pcap_udp"](pcap)

    assert packet_has_valid_ipv4_checksum(pcap.read_bytes())
    assert namespace["_pcap_ipv4_checksum_valid"](pcap) is True


def test_suricata_fails_when_positive_fixture_checksum_is_corrupted(tmp_path, monkeypatch):
    namespace = load_suricata_checks()
    production_rules = tmp_path / "production-rules" / "suricata.rules"
    monkeypatch.setitem(namespace, "SURICATA_RULES_PATH", production_rules)
    config = tmp_path / "suricata.yaml"
    config.write_text("# existing system configuration fixture\n", encoding="utf-8")
    write_pcap = namespace["_pcap_udp"]

    def corrupt_positive(path: Path, payload: bytes = b"HERIZON_LOCAL_PCAP_FIXTURE") -> None:
        write_pcap(path, payload)
        if path.name == "suricata-positive.pcap":
            packet = bytearray(path.read_bytes())
            packet[24 + 16 + 14 + 10] ^= 0x01
            path.write_bytes(packet)

    monkeypatch.setitem(namespace, "_pcap_udp", corrupt_positive)
    local, _ = namespace["_suricata_checks"](
        "/usr/bin/suricata", config, tmp_path, runner=fake_suricata_runner(tmp_path),
    )

    assert local["status"] == "FAIL"
    assert local["controls"]["positive_fixture_ipv4_checksum_valid"] is False
