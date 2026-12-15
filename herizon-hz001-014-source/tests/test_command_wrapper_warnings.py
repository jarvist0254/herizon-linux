"""Passive warning regressions: these command strings are never executed."""

import pytest

from li.command_knowledge import CommandKnowledge
from li.os_assistance_protocol import ShellState


STATE = ShellState("/home/tester/Documents", {}, {}, "bash")
WIPE = "rm -rf --no-preserve-root /"


@pytest.mark.parametrize("prefix", [
    "command -p", "command --", "sudo -p PROMPT", "sudo --prompt=PROMPT",
    "sudo -u root -p PROMPT --", "env -u EDITOR", "env --unset=EDITOR",
    "sudo -npPROMPT", "sudo --prompt PROMPT", "env -uEDITOR",
    "command -pp", "pkexec --user root", "doas -n -u root",
    "/usr/bin/sudo -p PROMPT", "/usr/bin/env -u EDITOR", "/bin/env -i",
    "env -u EDITOR LANG=C command -p sudo -n -p PROMPT",
])
def test_execution_wrappers_preserve_underlying_root_warning(tmp_path, prefix):
    query = f"{prefix} {WIPE}"
    effect = CommandKnowledge.classify_effects(query, STATE)
    name, args, uncertainty = CommandKnowledge(tmp_path / "absent")._parsed(query, STATE)
    assert effect.state == "available"
    assert any("wipe the OS" in warning for warning in effect.warnings)
    assert name == "rm"
    assert args == ["-rf", "--no-preserve-root", "/"]
    assert not uncertainty


@pytest.mark.parametrize("prefix", ["command -v", "command -V", "command -pv", "sudo -l", "sudo --list", "sudo -v", "builtin"])
def test_nonexecuting_or_unresolved_wrappers_do_not_claim_root_deletion(prefix):
    effect = CommandKnowledge.classify_effects(f"{prefix} {WIPE}", STATE)
    assert not any("wipe the OS" in warning for warning in effect.warnings)
    assert effect.state == "unknown"
    assert effect.uncertainty


@pytest.mark.parametrize("query", [
    f"sudo --invented {WIPE}", f"env --invented {WIPE}",
    f"command -x {WIPE}", "sudo -p", "env -u",
    f"env -S '{WIPE}'", f"sudo -s {WIPE}",
    f"sudo -R /tmp {WIPE}", "env -C /tmp rm -rf .",
    f"/tmp/sudo -p PROMPT {WIPE}", f"/usr/bin/command -p {WIPE}",
])
def test_unsupported_or_incomplete_wrappers_remain_uncertain(query):
    effect = CommandKnowledge.classify_effects(query, STATE)
    assert effect.state == "unknown"
    assert effect.uncertainty


def test_known_warning_survives_absent_inventory(tmp_path):
    result = CommandKnowledge(tmp_path / "absent").explain(WIPE, STATE)
    assert result.state == "unavailable"
    assert any("wipe the OS" in warning for warning in result.warnings)
    assert "inventory has not been built" in result.uncertainty


@pytest.mark.parametrize("failure", ["missing-program", "changed-status", "changed-binary", "changed-manual", "unreadable-manual", "untrusted-path", "shell-syntax"])
def test_known_warning_survives_unverified_command_claims(tmp_path, failure):
    root = tmp_path / "system"
    binary = root / "usr/bin/rm"
    manual = root / "usr/share/man/man1/rm.1"
    status = root / "var/lib/dpkg/status"
    package_list = root / "var/lib/dpkg/info/fixture-rm.list"
    files = {
        binary: b"fixture binary\n",
        manual: b".TH RM 1\n.SH OPTIONS\n.B -rf\n.B --no-preserve-root\n",
        status: b"Package: fixture-rm\nStatus: install ok installed\nVersion: 1\nArchitecture: amd64\n\n",
        package_list: b"/usr/bin/rm\n/usr/share/man/man1/rm.1\n",
    }
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    if failure == "unreadable-manual":
        compressed = manual.with_suffix(".1.gz")
        compressed.write_bytes(b"invalid gzip data")
        package_list.write_bytes(b"/usr/bin/rm\n/usr/share/man/man1/rm.1.gz\n")
    binary.chmod(0o755)
    knowledge = CommandKnowledge(tmp_path / "inventory")
    knowledge.build_inventory(system_root=root)
    query = WIPE
    if failure == "missing-program":
        knowledge._data["commands"].pop("rm")
    elif failure == "changed-status":
        status.write_bytes(files[status] + b"changed\n")
    elif failure == "changed-binary":
        binary.write_bytes(b"replacement\n")
    elif failure == "changed-manual":
        manual.write_bytes(b"replacement\n")
    elif failure == "untrusted-path":
        query = "/tmp/" + WIPE
    else:
        query += " | other-command"
    result = knowledge.explain(query, STATE)
    assert result.state in {"unavailable", "unknown"}
    assert result.uncertainty
    assert any("wipe the OS" in warning for warning in result.warnings)


def test_env_separator_after_assignment_is_not_an_execution_delimiter():
    result = CommandKnowledge.classify_effects(f"env LANG=C -- {WIPE}", STATE)
    assert not any("wipe the OS" in warning for warning in result.warnings)


def test_wrapper_option_value_is_not_itself_a_command():
    result = CommandKnowledge.classify_effects("sudo -p rm printf hello", STATE)
    assert not result.warnings


# --- Task Q4 additions: deeper nested wrappers and absolute wrapper binaries ---

@pytest.mark.parametrize("prefix", [
    "sudo -u root env -i",
    "sudo -n env -i",
    "sudo --preserve-env=EDITOR env -i",
    "env POD=x sudo -n",
    "env -i /bin/sudo -n",
    "env -u HOSTNAME LANG=C command -p sudo -n",
    "command sudo -n",
    "/bin/sudo -n env -i",
    "sudo -n command env -i",
    "env LANG=C /usr/bin/sudo -n",
])
def test_deeper_nested_and_absolute_wrappers_preserve_underlying_root_warning(tmp_path, prefix):
    query = f"{prefix} {WIPE}"
    effect = CommandKnowledge.classify_effects(query, STATE)
    name, args, uncertainty = CommandKnowledge(tmp_path / "absent")._parsed(query, STATE)
    assert effect.state == "available"
    assert any("wipe the OS" in warning for warning in effect.warnings)
    assert name == "rm"
    assert args == ["-rf", "--no-preserve-root", "/"]
    assert not uncertainty


@pytest.mark.parametrize("binary", ["/bin/rm", "/usr/bin/rm"])
def test_absolute_rm_binary_paths_keep_grounded_wipe_warning(tmp_path, binary):
    effect = CommandKnowledge.classify_effects(f"{binary} -rf --no-preserve-root /", STATE)
    assert effect.state == "available"
    assert any("wipe the OS" in warning for warning in effect.warnings)


@pytest.mark.parametrize("query", [
    "/usr/local/bin/sudo -n rm -rf --no-preserve-root /",
    "/usr/bin/sudo --invented rm -rf --no-preserve-root /",
    "/usr/bin/env -i /bin/env -S 'rm -rf /'",
    "/usr/bin/sudo -l rm -rf --no-preserve-root /",
])
def test_unsupported_absolute_wrappers_stay_uncertain_without_wipe_claim(query):
    effect = CommandKnowledge.classify_effects(query, STATE)
    assert effect.state == "unknown"
    assert effect.uncertainty
    assert not any("wipe the OS" in warning for warning in effect.warnings)


@pytest.mark.parametrize("query", [
    "rm --help",
    "sudo rm --help",
    "sudo -n rm --version",
    "man rm",
])
def test_option_queries_under_wrappers_do_not_claim_deletion(query):
    effect = CommandKnowledge.classify_effects(query, STATE)
    assert not any("Deletes" in warning or "wipe the OS" in warning or "directory tree" in warning for warning in effect.warnings)
