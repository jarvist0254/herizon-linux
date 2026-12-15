from __future__ import annotations

import shlex
import stat

import pytest

from li.command_knowledge import CommandKnowledge
from li.os_assistance_dispatch import AssistanceDispatch
from li.os_assistance_preferences import PreferencesStore
from li.os_assistance_protocol import ShellState

SHELL = ShellState("/home/tester", {}, {}, "bash")
CONTEXT = {"client": "bubble", "root_ids": [], "shell": "none"}


@pytest.mark.parametrize(
    "query,fragment,expected_state",
    [
        ("sudo sh -c 'rm -rf /'", "Recursive deletion targets the OS root", "available"),
        ("sudo env bash -c 'mkfs.ext4 /dev/sda'", "may modify /dev/sda", "available"),
        ("dash -c 'dd if=/dev/zero of=/dev/sda'", "may modify /dev/sda", "available"),
        ("sudo sh -c 'echo safe; rm -rf /'", "Recursive deletion targets the OS root", "unknown"),
    ],
)
def test_literal_nested_shell_commands_keep_destructive_warnings(query, fragment, expected_state):
    result = CommandKnowledge.classify_effects(query, SHELL)
    assert result.state == expected_state
    assert any(fragment in warning for warning in result.warnings)


def test_nested_rm_force_without_recursion_keeps_nonrecursive_distinction():
    result = CommandKnowledge.classify_effects("sudo sh -c 'rm -f /tmp/item'", SHELL)
    assert result.state == "available"
    assert any("named file(s)" in warning for warning in result.warnings)
    assert not any("OS root" in warning or "wipe the OS" in warning for warning in result.warnings)


@pytest.mark.parametrize(
    "query",
    [
        'sh -c "$CMD"',
        "bash -c 'rm -rf $(printf /)'",
        "sh -c 'if true; then rm -rf /; fi'",
        "sh -c 'eval rm -rf /'",
        "zsh -c 'rm -rf /'",
        "busybox sh -c 'rm -rf /'",
    ],
)
def test_dynamic_or_control_flow_shell_strings_fail_closed(query):
    result = CommandKnowledge.classify_effects(query, SHELL)
    assert result.state == "unknown"
    assert result.uncertainty
    assert any("shell" in value.lower() or "command string" in value.lower() for value in result.uncertainty)
    assert any("review" in warning.lower() or "not fully resolved" in warning.lower() for warning in result.warnings)


@pytest.mark.parametrize("query", [
    "hush -c 'rm -rf /'",
    "busybox hush -c 'rm -rf /'",
])
def test_hush_shell_wrappers_fail_closed(query):
    result = CommandKnowledge.classify_effects(query, SHELL)
    assert result.state == "unknown"
    assert result.uncertainty
    assert any("shell" in value.lower() for value in result.uncertainty)
    assert result.warnings


def test_nested_shell_depth_is_bounded():
    command = "rm -rf /"
    for shell in ("sh", "bash", "dash", "sh"):
        command = f"{shell} -c {shlex.quote(command)}"
    result = CommandKnowledge.classify_effects(command, SHELL)
    assert result.state == "unknown"
    assert result.uncertainty
    assert any("shell" in value.lower() for value in result.uncertainty)


def test_shell_c_script_length_is_bounded():
    query = "sh -c '" + ("x" * 4097) + "'"
    result = CommandKnowledge.classify_effects(query, SHELL)
    assert result.state == "unknown"
    assert result.uncertainty
    assert any("bound" in value.lower() or "command string" in value.lower() for value in result.uncertainty)
    assert result.warnings


def test_unsupported_shell_c_argument_shape_fails_closed():
    result = CommandKnowledge.classify_effects("sh -c 'rm -rf /' extra", SHELL)
    assert result.state == "unknown"
    assert result.uncertainty
    assert result.warnings


def test_redirection_only_shell_string_fails_closed_without_parser_crash():
    result = CommandKnowledge.classify_effects("sh -c '> /dev/sda'", SHELL)
    assert result.state == "unknown"
    assert any("overwrite block or device" in warning for warning in result.warnings)
    assert result.uncertainty


def test_benign_literal_shell_command_does_not_get_a_destructive_warning():
    result = CommandKnowledge.classify_effects("sh -c 'printf safe'", SHELL)
    assert result.state == "available"
    assert result.warnings == ()
    assert result.uncertainty == ()


def test_natural_language_dispatch_keeps_warning_for_nested_shell_command(tmp_path):
    from li.command_knowledge import CommandKnowledge

    class Manifest:
        def list_roots(self):
            return ()

    class Apps:
        def snapshot(self, app_id):
            raise PermissionError("not needed for explain")

    system = tmp_path / "system"
    binary = system / "usr/bin/rm"
    manual = system / "usr/share/man/man1/rm.1"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"fixture executable\n")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    manual.parent.mkdir(parents=True)
    manual.write_bytes(
        b'.TH RM 1\n.SH NAME\nrm - remove files or directories\n'
        b'.SH OPTIONS\n.TP\n.B -r\nRemove directories recursively.\n'
        b'.TP\n.B -f\nNever prompt.\n'
    )
    status = system / "var/lib/dpkg/status"
    status.parent.mkdir(parents=True)
    status.write_text(
        "Package: fixture-rm\nStatus: install ok installed\nVersion: 1\nArchitecture: amd64\n\n",
        encoding="utf-8",
    )
    owned = system / "var/lib/dpkg/info/fixture-rm.list"
    owned.parent.mkdir(parents=True)
    owned.write_text("/usr/bin/rm\n/usr/share/man/man1/rm.1\n", encoding="utf-8")

    knowledge = CommandKnowledge(tmp_path / "inventory")
    knowledge.build_inventory(system_root=system)
    prefs = PreferencesStore(tmp_path / "prefs")
    prefs.load()
    dispatch = AssistanceDispatch(prefs, manifest=Manifest(), knowledge=knowledge, apps=Apps())
    result = dispatch.explain({"query": "Explain sudo sh -c 'rm -rf /'"}, CONTEXT)

    assert result is not None
    assert any("Recursive deletion targets the OS root" in warning for warning in result["warnings"])
    assert "Recursive deletion targets the OS root" in result["answer"]
    assert result["actions"] == []
