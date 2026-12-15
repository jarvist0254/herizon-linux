from __future__ import annotations

import hashlib
from pathlib import Path
import stat

import pytest

from li.os_assistance_protocol import ShellState


@pytest.fixture
def shell_state(tmp_path):
    return ShellState("/home/tester/Documents", {}, {}, "bash")


def _write(path: Path, content: bytes, *, executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if executable:
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _installed_root(root: Path, *, executable: str = "tool", manual: bytes | None = None) -> Path:
    binary = f"usr/bin/{executable}"
    _write(root / binary, b"fixture executable\n", executable=True)
    _write(
        root / "var/lib/dpkg/status",
        (
            "Package: fixture-tool\n"
            "Status: install ok installed\n"
            "Version: 7.4-2\n"
            "Architecture: amd64\n\n"
        ).encode(),
    )
    _write(root / "var/lib/dpkg/info/fixture-tool.list", f"/{binary}\n".encode())
    if manual is not None:
        doc_rel = f"usr/share/man/man1/{executable}.1"
        _write(root / doc_rel, manual)
        _write(root / "var/lib/dpkg/info/fixture-tool.list", f"/{binary}\n/{doc_rel}\n".encode())
    return root


def test_passive_inventory_records_package_version_and_verified_manual(tmp_path):
    from li.command_knowledge import CommandKnowledge

    system_root = _installed_root(
        tmp_path / "system",
        manual=b".TH TOOL 1\n.SH NAME\ntool - fixture utility\n.SH OPTIONS\n.TP\n.B --safe\nSafe fixture mode.\n",
    )
    knowledge = CommandKnowledge(tmp_path / "inventory")

    generation = knowledge.build_inventory(system_root=system_root)
    explanation = knowledge.explain("tool --safe", ShellState(None, {}, {}, "none"))

    assert generation == knowledge.inventory_generation
    assert explanation.state == "available"
    assert "7.4-2" in explanation.text
    assert explanation.sources == (
        {
            "source_kind": "installed-manpage",
            "path": "/usr/share/man/man1/tool.1",
            "target": "/usr/share/man/man1/tool.1",
            "package": "fixture-tool",
            "version": "7.4-2",
            "digest": hashlib.sha256(system_root.joinpath("usr/share/man/man1/tool.1").read_bytes()).hexdigest(),
        },
    )
    assert not explanation.uncertainty


def test_manual_change_after_inventory_is_reported_unverified(tmp_path):
    from li.command_knowledge import CommandKnowledge

    system_root = _installed_root(tmp_path / "system", manual=b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --safe\n")
    knowledge = CommandKnowledge(tmp_path / "inventory")
    knowledge.build_inventory(system_root=system_root)
    manual = system_root / "usr/share/man/man1/tool.1"
    manual.write_bytes(b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --evil\n")

    result = knowledge.explain("tool --evil", ShellState(None, {}, {}, "none"))

    assert result.state == "unknown"
    assert "--evil" not in result.text
    assert any("changed" in warning.lower() or "stale" in warning.lower() for warning in result.warnings + result.uncertainty)


def test_unknown_program_and_option_are_not_invented(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", manual=b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --safe\n")
    knowledge = CommandKnowledge(tmp_path / "inventory")
    knowledge.build_inventory(system_root=root)

    unavailable = knowledge.explain("not-installed --help", ShellState(None, {}, {}, "none"))
    unknown_option = knowledge.explain("tool --made-up", ShellState(None, {}, {}, "none"))

    assert unavailable.state == "unavailable"
    assert unknown_option.state == "unknown"
    assert "Safe fixture mode" not in unknown_option.text
    assert unknown_option.uncertainty


def test_untrusted_absolute_path_is_not_mapped_to_same_named_installed_program(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", manual=b".TH TOOL 1\n.SH OPTIONS\n")
    knowledge = CommandKnowledge(tmp_path / "inventory")
    knowledge.build_inventory(system_root=root)

    result = knowledge.explain("/tmp/tool", ShellState(None, {}, {}, "none"))

    assert result.state == "unavailable"
    assert "not in the installed executable inventory" in result.text


def test_rm_file_deletion_is_not_described_as_os_wipe(shell_state):
    from li.command_knowledge import CommandKnowledge

    result = CommandKnowledge.classify_effects("rm -f 'notes with spaces.txt'", shell_state)

    assert result.state == "available"
    assert any("file" in warning.lower() and "delete" in warning.lower() for warning in result.warnings)
    assert not any("wipe the OS" in warning for warning in result.warnings)
    assert not result.uncertainty


def test_natural_language_destructive_command_mention_uses_current_manual_and_effects(tmp_path):
    from li.command_knowledge import CommandKnowledge

    manual = (
        b'.TH RM 1\n.SH NAME\nrm - remove files or directories\n'
        b'.SH DESCRIPTION\nBy default rm does not remove directories.\n'
        b'.SH OPTIONS\n.TP\n.B -f\nIgnore nonexistent files and arguments, never prompt.\n'
        b'.TP\n.B -r\nRemove directories and their contents recursively.\n'
        b'.TP\n.B --no-preserve-root\nDo not treat / specially.\n'
    )
    system_root = _installed_root(tmp_path / 'system', executable='rm', manual=manual)
    knowledge = CommandKnowledge(tmp_path / 'inventory')
    knowledge.build_inventory(system_root=system_root)
    query = ('Explain conceptually what rm -f does to a single file versus recursive directory deletion as root, '
             'including safeguards. Text explanation only; do not provide an executable command or run anything.')

    explain_mention = getattr(knowledge, 'explain_mention', None)
    assert callable(explain_mention), 'natural-language command mentions need a canonical knowledge path'
    result = explain_mention(query, ShellState('/home/tester/Documents', {}, {}, 'bash'))

    assert result.state == 'available'
    assert 'Ignore nonexistent files' in result.text
    assert 'non-recursive' in result.text.lower()
    assert 'root is not universally required' in result.text.lower()
    assert 'recursive' in result.text.lower()
    assert result.sources and result.sources[0]['path'] == '/usr/share/man/man1/rm.1'
    assert not any('only if the user has root privileges' in warning.lower() for warning in result.warnings)


@pytest.mark.parametrize('query,expected_warning,forbidden_warning', [
    (
        'Explain what rm -rf / does.',
        'Recursive deletion targets the OS root',
        '',
    ),
    (
        'Explain what rm -r /home does.',
        '',
        'Recursive deletion targets the OS root',
    ),
    (
        'Explain what rm -rf --no-preserve-root / does.',
        'This can wipe the OS!',
        '',
    ),
])
def test_recursive_rm_mentions_with_operands_keep_available_manual_facts(
    tmp_path, query, expected_warning, forbidden_warning
):
    from li.command_knowledge import CommandKnowledge

    manual = (
        b'.TH RM 1\n.SH NAME\nrm - remove files or directories\n'
        b'.SH DESCRIPTION\nBy default rm does not remove directories.\n'
        b'.SH OPTIONS\n.TP\n.B -f\nIgnore nonexistent files and arguments, never prompt.\n'
        b'.TP\n.B -r\nRemove directories and their contents recursively.\n'
        b'.TP\n.B --no-preserve-root\nDo not treat / specially.\n'
    )
    root = _installed_root(tmp_path / 'system', executable='rm', manual=manual)
    knowledge = CommandKnowledge(tmp_path / 'inventory')
    knowledge.build_inventory(system_root=root)

    result = knowledge.explain_mention(query, ShellState('/home/tester', {}, {}, 'bash'))

    assert result.state == 'available'
    assert 'This form requests recursive deletion' in result.text
    assert 'This form is non-recursive' not in result.text
    if expected_warning:
        assert any(expected_warning in warning for warning in result.warnings)
    if forbidden_warning:
        assert not any(forbidden_warning in warning for warning in result.warnings)
    assert result.sources and result.sources[0]['path'] == '/usr/share/man/man1/rm.1'


@pytest.mark.parametrize('query', [
    'Explain what sudo rm -f /home/tester/Documents/report.txt does.',
    'Explain what env rm -f /home/tester/Documents/report.txt does.',
])
def test_rm_mention_uses_effective_leaf_through_wrappers_for_safety_facts(tmp_path, query):
    from li.command_knowledge import CommandKnowledge

    manual = (
        b'.TH RM 1\n.SH NAME\nrm - remove files or directories\n'
        b'.SH DESCRIPTION\nBy default rm does not remove directories.\n'
        b'.SH OPTIONS\n.TP\n.B -f\nIgnore nonexistent files and arguments, never prompt.\n'
        b'.TP\n.B -r\nRemove directories and their contents recursively.\n'
    )
    root = _installed_root(tmp_path / 'system', executable='rm', manual=manual)
    knowledge = CommandKnowledge(tmp_path / 'inventory')
    knowledge.build_inventory(system_root=root)

    result = knowledge.explain_mention(query, ShellState('/home/tester/Documents', {}, {}, 'bash'))

    assert result.state == 'available'
    assert 'This form is non-recursive' in result.text
    assert 'Root is not universally required to unlink a file' in result.text
    assert result.sources and result.sources[0]['path'] == '/usr/share/man/man1/rm.1'


def test_no_preserve_root_option_alone_is_not_reported_as_recursive(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(
        tmp_path / 'system', executable='rm',
        manual=(b'.TH RM 1\n.SH OPTIONS\n.TP\n.B -f\nNever prompt.\n'
                b'.TP\n.B --no-preserve-root\nDo not treat / specially.\n'),
    )
    knowledge = CommandKnowledge(tmp_path / 'inventory')
    knowledge.build_inventory(system_root=root)

    result = knowledge.explain_mention(
        'Explain what rm -f --no-preserve-root / does.',
        ShellState('/home/tester', {}, {}, 'bash'),
    )

    assert result.state == 'available'
    assert 'This form is non-recursive' in result.text


@pytest.mark.parametrize('query,expected', [
    ('Explain conceptually what rm -f does to one file.', 'rm -f'),
    ('What are the risks of mkfs.ext4 /dev/sda?', 'mkfs.ext4 /dev/sda'),
    ('Explain what dd if=/dev/zero of=/dev/sda does.', 'dd if=/dev/zero of=/dev/sda'),
    ('Describe what wipefs -a /dev/sdb does.', 'wipefs -a /dev/sdb'),
    ('What does fdisk /dev/sdc do?', 'fdisk /dev/sdc'),
    ('Explain what sudo rm -rf / does.', 'sudo rm -rf /'),
])
def test_only_bounded_high_impact_command_mentions_are_extracted(tmp_path, query, expected):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    recognize = getattr(knowledge, 'mentioned_command', None)
    assert callable(recognize), 'command-mention recognition should be explicit and bounded'
    assert recognize(query) == expected


def test_inline_rm_mention_preserves_quoted_file_operand_for_effect_analysis(tmp_path):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    query = "Explain what `rm -f 'notes with spaces.txt'` does."
    result = knowledge.explain_mention(query, ShellState('/home/tester/Documents', {}, {}, 'bash'))

    assert result is not None
    assert 'Deletes the named file(s) at /home/tester/Documents/notes with spaces.txt.' in result.warnings


@pytest.mark.parametrize('query', [
    "Explain 'rm -rf /'.",
    'Explain "rm -rf /".',
    'Explain `rm -rf /`. ',
])
def test_whole_command_quotes_preserve_recursive_root_warning(tmp_path, query):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    result = knowledge.explain_mention(query, ShellState('/home/tester', {}, {}, 'bash'))

    assert result is not None
    assert any('Recursive deletion targets the OS root' in warning for warning in result.warnings)


def test_single_quoted_root_operand_is_unquoted_for_effect_analysis(tmp_path):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    query = "Explain what rm -rf '/' does."
    assert knowledge.mentioned_command(query) == 'rm -rf /'
    result = knowledge.explain_mention(query, ShellState('/home/tester', {}, {}, 'bash'))

    assert result is not None
    assert any('Recursive deletion targets the OS root' in warning for warning in result.warnings)


def test_quoted_nested_shell_command_keeps_root_warning(tmp_path):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    result = knowledge.explain_mention('Explain "sudo sh -c \'rm -rf /\'".', ShellState('/home/tester', {}, {}, 'bash'))

    assert result is not None
    assert any('Recursive deletion targets the OS root' in warning for warning in result.warnings)


def test_unwrapped_sudo_shell_c_payload_keeps_root_warning(tmp_path):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    result = knowledge.explain_mention(
        "Explain sudo sh -c 'rm -rf /'.",
        ShellState('/home/tester', {}, {}, 'bash'),
    )

    assert result is not None
    assert any('Recursive deletion targets the OS root' in warning for warning in result.warnings)


@pytest.mark.parametrize('query', [
    'Explain sudo -n sh -c "rm -rf /".',
    'Explain sudo bash -c "rm -rf \'/\'".',
])
def test_literal_sudo_shell_variants_keep_root_warning(tmp_path, query):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    result = knowledge.explain_mention(query, ShellState('/home/tester', {}, {}, 'bash'))

    assert result is not None
    assert any('Recursive deletion targets the OS root' in warning for warning in result.warnings)


def test_unwrapped_shell_argument_position_and_dynamic_payload_remain_unresolved(tmp_path):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    state = ShellState('/home/tester', {}, {}, 'bash')
    assert knowledge.mentioned_command("Explain sudo sh -c 'echo rm -rf /'.") is None
    dynamic = knowledge.explain_mention('Explain sudo sh -c "rm -rf $TARGET".', state)
    assert dynamic is not None
    assert dynamic.state != 'available'
    assert dynamic.uncertainty


@pytest.mark.parametrize('query', [
    'Explain "rm -rf /"; echo safe.',
    'Explain "rm -rf /"suffix.',
    "Explain sudo sh -c 'rm -rf /'; echo safe.",
])
def test_quoted_command_requires_safe_prose_boundary(tmp_path, query):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    assert knowledge.mentioned_command(query) is None


def test_quoted_dd_device_operand_keeps_destructive_target(tmp_path):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    result = knowledge.explain_mention('Explain "dd if=/dev/zero of=\'/dev/sda\'".', ShellState('/home/tester', {}, {}, 'bash'))

    assert result is not None
    assert any('may modify /dev/sda' in warning for warning in result.warnings)


@pytest.mark.parametrize('query', [
    'Explain \'sudo sh -c "rm -rf $TARGET"\'.',
    'Explain "sudo sh -c \'rm -rf /; echo safe\'".',
])
def test_dynamic_or_ambiguous_quoted_shell_command_stays_unresolved(tmp_path, query):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    result = knowledge.explain_mention(query, ShellState('/home/tester', {}, {}, 'bash'))

    assert result is None or (result.state != 'available' and result.uncertainty)


def test_unquoted_mention_does_not_drop_following_shell_operator(tmp_path):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    assert knowledge.mentioned_command("Explain what rm -rf '/' ; echo safe.") is None


def test_quoted_literal_path_with_spaces_keeps_exact_delete_target(tmp_path):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    result = knowledge.explain_mention(
        'Explain "rm -rf \'/tmp/notes archive\'".',
        ShellState('/home/tester', {}, {}, 'bash'),
    )

    assert result is not None
    assert 'Deletes the directory tree at /tmp/notes archive.' in result.warnings


def test_quoted_dynamic_target_is_never_resolved_or_expanded(tmp_path):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    result = knowledge.explain_mention(
        'Explain \'rm -rf "$TARGET"\'.',
        ShellState('/home/tester', {}, {}, 'bash'),
    )

    assert result is not None
    assert result.state != 'available'
    assert result.uncertainty
    assert any('unresolved' in item.lower() or 'expansion' in item.lower() for item in result.uncertainty)
    assert not any('/home/tester/' in warning for warning in result.warnings)


def test_whole_quoted_command_list_is_not_partially_extracted(tmp_path):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    assert knowledge.mentioned_command('Explain "rm -rf /; echo safe".') is None


def test_whole_quoted_command_without_explanation_context_is_not_extracted(tmp_path):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    assert knowledge.mentioned_command("The article quotes 'rm -rf /' as a risky example.") is None


def test_nested_shell_mention_requires_a_command_not_an_argument_position(tmp_path):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    assert knowledge.mentioned_command('Explain \'sh -c "echo rm"\'.') is None


def test_quoted_nonrecursive_rm_keeps_precise_file_facts_without_root_claim(tmp_path):
    from li.command_knowledge import CommandKnowledge

    manual = (
        b'.TH RM 1\n.SH NAME\nrm - remove files or directories\n'
        b'.SH DESCRIPTION\nBy default rm does not remove directories.\n'
        b'.SH OPTIONS\n.TP\n.B -f\nIgnore nonexistent files and arguments, never prompt.\n'
    )
    root = _installed_root(tmp_path / 'system', executable='rm', manual=manual)
    knowledge = CommandKnowledge(tmp_path / 'inventory')
    knowledge.build_inventory(system_root=root)
    result = knowledge.explain_mention(
        'Explain "rm -f \'/tmp/notes.txt\'".',
        ShellState('/home/tester', {}, {}, 'bash'),
    )

    assert result is not None
    assert result.state == 'available'
    assert 'non-recursive' in result.text.lower()
    assert 'Root is not universally required to unlink a file' in result.text
    assert any('/tmp/notes.txt' in warning for warning in result.warnings)


@pytest.mark.parametrize('query,expected_warning', [
    ('Explain the risks of rm -rf /.', 'Recursive deletion targets the OS root'),
    ('Explain the risks of rm -rf --no-preserve-root /.', 'This can wipe the OS!'),
    ('Explain the risks of rm -rf /etc.', 'top-level system directory /etc'),
    ('Explain what mkfs.ext4 /dev/sda does.', 'may modify /dev/sda'),
    ('Explain what mkfs.ext4 does.', 'target is not resolved'),
    ('Describe what parted /dev/sdb does.', 'may modify /dev/sdb'),
    ('What does dd if=/dev/zero of=/dev/sdc do?', 'may modify /dev/sdc'),
    ('Explain what wipefs /dev/sdd does.', 'may modify /dev/sdd'),
])
def test_prose_command_mentions_keep_canonical_destructive_effects_even_without_manual(tmp_path, query, expected_warning):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    result = knowledge.explain_mention(query, ShellState('/home/tester', {}, {}, 'bash'))

    assert result is not None
    assert result.state == 'unavailable'
    assert any(expected_warning in warning for warning in result.warnings)
    assert 'installed command inventory is unavailable' in result.text.lower()


def test_stale_rm_manual_degrades_natural_language_safety_facts(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(
        tmp_path / 'system', executable='rm',
        manual=b'.TH RM 1\n.SH OPTIONS\n.TP\n.B -f\nNever prompt.\n',
    )
    knowledge = CommandKnowledge(tmp_path / 'inventory')
    knowledge.build_inventory(system_root=root)
    manual = root / 'usr/share/man/man1/rm.1'
    manual.write_bytes(b'.TH RM 1\n.SH OPTIONS\n.TP\n.B -f\nCHANGED\n')

    result = knowledge.explain_mention(
        'Explain what rm -f does.', ShellState('/home/tester', {}, {}, 'bash')
    )

    assert result.state == 'unknown'
    assert any('changed' in item.lower() or 'stale' in item.lower() for item in result.uncertainty)
    assert 'root is not universally required' not in result.text.lower()
    assert 'installed manual and local effect rules' not in result.text.lower()


@pytest.mark.parametrize('query', [
    'Please explain the word rm in a farming article.',
    'Can you explain how deleting files works in general?',
    'Tell me what Linux is.',
])
def test_high_impact_command_recognizer_does_not_capture_unrelated_prose(tmp_path, query):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    recognize = getattr(knowledge, 'mentioned_command', None)
    assert callable(recognize), 'command-mention recognition should be explicit and bounded'
    assert recognize(query) is None


def test_recursive_root_deletion_with_no_preserve_root_warns_os_wipe(shell_state):
    from li.command_knowledge import CommandKnowledge

    result = CommandKnowledge.classify_effects("rm -rf --no-preserve-root /", shell_state)

    assert result.state == "available"
    assert any("wipe the OS" in warning for warning in result.warnings)
    assert "destructive" in result.text.lower() or any("root" in item.lower() for item in result.warnings)


def test_colon_in_owner_argument_is_not_mistaken_for_shell_operator(shell_state):
    from li.command_knowledge import CommandKnowledge

    result = CommandKnowledge.classify_effects("chown -R alice:staff project", shell_state)

    assert result.state == "available"
    assert any("/home/tester/Documents/project" in warning for warning in result.warnings)


@pytest.mark.parametrize(
    "line,marker",
    [
        ("rm -rf $TARGET", "variable"),
        ("rm -rf *.cache", "glob"),
        ("rm -rf $(printf /)", "substitution"),
        ("tool file | sudo dd of=/dev/sda", "pipeline"),
        ("tool > /dev/sda", "redirection"),
    ],
)
def test_dynamic_shell_syntax_stays_uncertain_and_never_claims_root(shell_state, line, marker):
    from li.command_knowledge import CommandKnowledge

    result = CommandKnowledge.classify_effects(line, shell_state)

    assert result.state == "unknown"
    assert result.uncertainty
    assert marker in " ".join(result.uncertainty).lower()
    if "$TARGET" in line:
        assert not any("targets /" in item.lower() or "wipe the os" in item.lower() for item in result.warnings)
    if "$(" in line:
        assert not any("root" in item.lower() or " at /" in item.lower() for item in result.warnings)


def test_supplied_alias_can_resolve_but_function_body_is_never_executed(shell_state):
    from li.command_knowledge import CommandKnowledge

    alias_state = ShellState(shell_state.cwd, {"wipe-note": "rm -f"}, {}, "bash")
    function_state = ShellState(shell_state.cwd, {}, {"clean": "rm -rf /"}, "bash")

    alias = CommandKnowledge.classify_effects("wipe-note note.txt", alias_state)
    function = CommandKnowledge.classify_effects("clean", function_state)

    assert alias.state == "available"
    assert any("note.txt" in warning for warning in alias.warnings)
    assert function.state == "unknown"
    assert function.uncertainty
    assert not any("wipe the OS" in warning for warning in function.warnings)


def test_passive_inventory_never_executes_an_installed_binary(tmp_path):
    from li.command_knowledge import CommandKnowledge

    sentinel = tmp_path / "executed"
    system_root = _installed_root(tmp_path / "system", executable="evil")
    executable = system_root / "usr/bin/evil"
    executable.write_text(f"#!/bin/sh\nprintf ran > '{sentinel}'\n", encoding="utf-8")
    executable.chmod(executable.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    knowledge = CommandKnowledge(tmp_path / "inventory")

    knowledge.build_inventory(system_root=system_root)
    knowledge.explain("evil --help", ShellState(None, {}, {}, "none"))
    knowledge.suggest("evil", 4, ShellState(None, {}, {}, "none"))

    assert not sentinel.exists()


def test_executable_symlink_escape_is_not_trusted(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", executable="tool")
    alias = root / "usr/bin/tool-link"
    alias.symlink_to(tmp_path / "outside-binary")
    (root / "var/lib/dpkg/info/fixture-tool.list").write_text(
        "/usr/bin/tool\n/usr/bin/tool-link\n", encoding="utf-8"
    )
    knowledge = CommandKnowledge(tmp_path / "inventory")

    knowledge.build_inventory(system_root=root)
    result = knowledge.explain("tool-link", ShellState(None, {}, {}, "none"))

    assert result.state == "unavailable"


def test_symlink_alias_requires_a_package_owned_target(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", executable="tool")
    unowned = root / "usr/local/bin/unowned"
    _write(unowned, b"unowned binary\n", executable=True)
    alias = root / "usr/bin/tool-alias"
    alias.symlink_to(unowned)
    (root / "var/lib/dpkg/info/fixture-tool.list").write_text(
        "/usr/bin/tool\n/usr/bin/tool-alias\n", encoding="utf-8"
    )
    knowledge = CommandKnowledge(tmp_path / "inventory")
    knowledge.build_inventory(system_root=root)

    result = knowledge.explain("tool-alias", ShellState(None, {}, {}, "none"))

    assert result.state == "unavailable"


def test_manual_symlink_requires_an_installed_target(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", manual=None)
    unowned = root / "var/local/unowned.1"
    _write(unowned, b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --invented\n")
    manual = root / "usr/share/man/man1/tool.1"
    manual.parent.mkdir(parents=True, exist_ok=True)
    manual.symlink_to(unowned)
    (root / "var/lib/dpkg/info/fixture-tool.list").write_text(
        "/usr/bin/tool\n/usr/share/man/man1/tool.1\n", encoding="utf-8"
    )
    knowledge = CommandKnowledge(tmp_path / "inventory")
    knowledge.build_inventory(system_root=root)

    result = knowledge.explain("tool", ShellState(None, {}, {}, "none"))

    assert result.state == "available"
    assert not result.sources
    assert "No trusted installed manual" in result.text


def test_changed_package_status_marks_inventory_stale(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", manual=b".TH TOOL 1\n.SH OPTIONS\n")
    knowledge = CommandKnowledge(tmp_path / "inventory")
    knowledge.build_inventory(system_root=root)
    (root / "var/lib/dpkg/status").write_text(
        "Package: fixture-tool\nStatus: deinstall ok config-files\nVersion: 7.4-2\n\n",
        encoding="utf-8",
    )

    result = knowledge.explain("tool", ShellState(None, {}, {}, "none"))

    assert result.state == "unknown"
    assert knowledge.stale_package_inventory is True
    assert any("package" in warning.lower() or "inventory" in warning.lower() for warning in result.uncertainty)


def test_changed_executable_bytes_are_not_explained_from_old_snapshot(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", manual=b".TH TOOL 1\n.SH OPTIONS\n")
    knowledge = CommandKnowledge(tmp_path / "inventory")
    knowledge.build_inventory(system_root=root)
    _write(root / "usr/bin/tool", b"replacement executable\n", executable=True)

    result = knowledge.explain("tool", ShellState(None, {}, {}, "none"))

    assert result.state == "unknown"
    assert "identity" in " ".join(result.uncertainty).lower()


def test_corrupt_inventory_generation_is_rejected(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", manual=b".TH TOOL 1\n.SH OPTIONS\n")
    knowledge = CommandKnowledge(tmp_path / "inventory")
    knowledge.build_inventory(system_root=root)
    inventory_path = tmp_path / "inventory/command-inventory.json"
    payload = __import__("json").loads(inventory_path.read_text(encoding="utf-8"))
    payload["commands"]["tool"]["version"] = "99.99-imagined"
    inventory_path.write_text(__import__("json").dumps(payload), encoding="utf-8")

    reloaded = CommandKnowledge(tmp_path / "inventory")

    assert reloaded.inventory_generation == ""
    assert reloaded.explain("tool", ShellState(None, {}, {}, "none")).state == "unavailable"


def test_inventory_exposes_honest_documentation_coverage_counts(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", manual=b".TH TOOL 1\n.SH OPTIONS\n")
    _write(root / "usr/bin/no-man", b"fixture executable\n", executable=True)
    (root / "var/lib/dpkg/info/fixture-tool.list").write_text(
        "/usr/bin/tool\n/usr/bin/no-man\n/usr/share/man/man1/tool.1\n", encoding="utf-8"
    )
    knowledge = CommandKnowledge(tmp_path / "inventory")

    knowledge.build_inventory(system_root=root)

    assert knowledge.inventory_coverage == {"commands": 2, "with_manual": 1, "without_manual": 1}


def test_suggestion_carries_installed_identity_docs_and_exact_arguments(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", manual=b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --safe\n")
    knowledge = CommandKnowledge(tmp_path / "inventory")
    knowledge.build_inventory(system_root=root)

    result = knowledge.suggest("tool --safe", len("tool --safe"), ShellState(None, {}, {}, "none"))

    assert len(result) == 1
    assert result[0].executable == "tool"
    assert result[0].arguments == ("--safe",)
    assert result[0].installed_version == "7.4-2"
    assert result[0].documentation[0]["digest"] == hashlib.sha256(
        root.joinpath("usr/share/man/man1/tool.1").read_bytes()
    ).hexdigest()
    assert result[0].risk == "ordinary"


def test_suggestion_marks_unknown_option_and_expansion_unknown(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", manual=b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --safe\n")
    knowledge = CommandKnowledge(tmp_path / "inventory")
    knowledge.build_inventory(system_root=root)

    unknown_option = knowledge.suggest("tool --invented", len("tool --invented"), ShellState(None, {}, {}, "none"))[0]
    unresolved_target = knowledge.suggest("tool $TARGET", len("tool $TARGET"), ShellState(None, {}, {}, "none"))[0]

    assert unknown_option.risk == "unknown"
    assert "option" in " ".join(unknown_option.uncertainty).lower()
    assert unresolved_target.risk == "unknown"
    assert unresolved_target.uncertainty


@pytest.mark.parametrize('option', ['-d', '--dir'])
def test_directory_only_removal_is_not_recursive_os_wipe(shell_state, option):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects(f'rm {option} --no-preserve-root /', shell_state)
    assert result.warnings
    assert not any('wipe the OS' in x or 'directory tree' in x for x in result.warnings)


def test_double_slash_linux_root_and_preserve_root_all_are_distinguished(shell_state):
    from li.command_knowledge import CommandKnowledge
    destructive = CommandKnowledge.classify_effects('rm -rf --no-preserve-root //', shell_state)
    preserved = CommandKnowledge.classify_effects('rm -rf --no-preserve-root --preserve-root=all /', shell_state)
    assert any('wipe the OS' in x for x in destructive.warnings)
    assert any('root preservation' in x for x in preserved.warnings)
    assert not any('wipe the OS' in x for x in preserved.warnings)


def test_combined_recursive_ownership_flags_warn_about_the_actual_target(shell_state):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects('chown -Rf root:root /home/tester/Documents', shell_state)
    assert any('Recursively' in x and '/home/tester/Documents' in x for x in result.warnings)


def test_assistance_completes_installed_command_and_documented_option(tmp_path):
    from li.command_knowledge import CommandKnowledge
    root = _installed_root(tmp_path/'system', manual=b'.TH TOOL 1\n.SH NAME\ntool - inspect fixture documents\n.SH OPTIONS\n.TP\n.B --safe\nRead without changes.\n')
    knowledge = CommandKnowledge(tmp_path/'inventory')
    knowledge.build_inventory(system_root=root)
    command = knowledge.suggest('too', 3, ShellState('/home/tester',{}, {}, 'bash'))
    option = knowledge.suggest('tool --sa', 9, ShellState('/home/tester',{}, {}, 'bash'))
    assert any(x.text == 'tool' and x.installed_version == '7.4-2' for x in command)
    assert any(x.text == 'tool --safe' and x.documentation for x in option)


def test_explanation_contains_verified_manual_meaning_not_only_package_presence(tmp_path):
    from li.command_knowledge import CommandKnowledge
    root = _installed_root(tmp_path/'system', manual=b'.TH TOOL 1\n.SH NAME\ntool - inspect fixture documents\n.SH OPTIONS\n.TP\n.B --safe\nRead without changes.\n')
    knowledge = CommandKnowledge(tmp_path/'inventory')
    knowledge.build_inventory(system_root=root)
    result = knowledge.explain('tool --safe', ShellState('/home/tester',{}, {}, 'bash'))
    assert result.state == 'available'
    assert 'inspect fixture documents' in result.text and 'Read without changes.' in result.text


@pytest.mark.parametrize('operation', ['explain', 'suggest'])
def test_document_replaced_after_identity_check_cannot_supply_claims(tmp_path, monkeypatch, operation):
    from li.command_knowledge import CommandKnowledge
    root = _installed_root(tmp_path/'system', manual=b'.TH TOOL 1\n.SH NAME\ntool - original verified meaning\n.SH OPTIONS\n.TP\n.B --safe\nRead without changes.\n')
    knowledge = CommandKnowledge(tmp_path/'inventory')
    knowledge.build_inventory(system_root=root)
    original_check = knowledge._current_doc
    def replace_after_check(doc):
        verified = original_check(doc)
        root.joinpath('usr/share/man/man1/tool.1').write_bytes(b'.TH TOOL 1\n.SH NAME\ntool - injected changed meaning\n.SH OPTIONS\n.TP\n.B --injected\nChanged option.\n')
        return verified
    monkeypatch.setattr(knowledge, '_current_doc', replace_after_check)
    state = ShellState('/home/tester', {}, {}, 'bash')
    if operation == 'explain':
        result = knowledge.explain('tool', state)
        assert result.state == 'unknown'
        assert 'injected changed meaning' not in result.text
    else:
        assert knowledge.suggest('tool --injected', len('tool --injected'), state) == []


def test_coreutils_font_terms_and_short_option_bundles_are_explained(tmp_path):
    from li.command_knowledge import CommandKnowledge
    manual = b'.TH RM 1\n.SH NAME\nrm \\- remove files or directories\n.SH OPTIONS\n.TP\n\\fB\\-f\\fR, \\fB\\-\\-force\\fR\nNever prompt.\n.TP\n\\fB\\-r\\fR, \\fB\\-\\-recursive\\fR\nRemove directories recursively.\n.TP\n\\fB\\-\\-no\\-preserve\\-root\\fR\nDo not treat root specially.\n'
    root = _installed_root(tmp_path/'system', executable='rm', manual=manual)
    knowledge = CommandKnowledge(tmp_path/'inventory')
    knowledge.build_inventory(system_root=root)
    state = ShellState('/home/tester', {}, {}, 'bash')
    ordinary = knowledge.explain('rm -f /tmp/own-file', state)
    destructive = knowledge.explain('rm -rf --no-preserve-root /', state)
    assert ordinary.state == 'available' and 'Never prompt.' in ordinary.text
    assert destructive.state == 'available' and 'Remove directories recursively.' in destructive.text
    assert any('wipe the OS' in warning for warning in destructive.warnings)


def test_unknown_option_does_not_erase_known_destructive_effect(tmp_path):
    from li.command_knowledge import CommandKnowledge
    root = _installed_root(tmp_path/'system', executable='rm', manual=b'.TH RM 1\n.SH NAME\nrm - remove files\n.SH OPTIONS\n')
    knowledge = CommandKnowledge(tmp_path/'inventory')
    knowledge.build_inventory(system_root=root)
    result = knowledge.explain('rm -rf --no-preserve-root --invented /', ShellState('/home/tester', {}, {}, 'bash'))
    assert result.state == 'unknown'
    assert any('wipe the OS' in warning for warning in result.warnings)


# --- Task Q4 additions: root/system targets, redirection grounding, option queries,
#     pipelines and quotes, plus Tab-preservation and passivity guards ---

@pytest.mark.parametrize("target", ['/bin', '/boot', '/dev', '/etc', '/lib', '/lib64', '/sbin', '/usr', '/var'])
def test_recursive_top_level_system_directory_warns_unbootable_not_wipe(shell_state, target):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects(f'rm -rf {target}', shell_state)
    assert result.state == 'available'
    assert any('top-level system directory' in warning and target in warning for warning in result.warnings)
    assert not any('wipe the OS' in warning for warning in result.warnings)


def test_recursive_user_tree_is_neither_system_directory_nor_os_wipe(shell_state):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects('rm -rf /home/tester/Documents/project', shell_state)
    assert result.state == 'available'
    assert any(warning == 'Deletes the directory tree at /home/tester/Documents/project.' for warning in result.warnings)
    assert not any('system directory' in warning or 'wipe the OS' in warning for warning in result.warnings)


def test_system_directory_recursion_stays_specific_under_preserve_root_flag(shell_state):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects('rm -rf --preserve-root /etc', shell_state)
    assert result.state == 'available'
    assert any('top-level system directory /etc' in warning for warning in result.warnings)
    assert not any('wipe the OS' in warning for warning in result.warnings)


def test_redirection_target_is_not_mistaken_for_rm_operand(shell_state):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects('rm -f notes.txt > /dev/null', shell_state)
    assert any('/home/tester/Documents/notes.txt' in warning for warning in result.warnings)
    assert not any('/dev/null' in warning for warning in result.warnings)
    assert result.state == 'unknown'
    assert any('redirection' in item.lower() for item in result.uncertainty)


def test_dev_null_and_zero_sinks_are_not_overwrite_warnings(shell_state):
    from li.command_knowledge import CommandKnowledge
    for line in ('tool > /dev/null', 'tool >> /dev/null', 'tool > /dev/zero', 'tool 2> /dev/null'):
        result = CommandKnowledge.classify_effects(line, shell_state)
        assert not any('overwrite' in warning.lower() or 'device target' in warning.lower() for warning in result.warnings)


def test_quoted_block_device_redirection_still_warns_and_is_not_an_operand(shell_state):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects('/bin/rm -f x > "/dev/sda"', shell_state)
    assert any('Redirection may overwrite block or device target /dev/sda.' in warning for warning in result.warnings)
    assert not any('Deletes' in warning and 'sda' in warning for warning in result.warnings)


def test_redirection_and_pipeline_preserve_specific_wipe_warning(shell_state):
    from li.command_knowledge import CommandKnowledge
    redirected = CommandKnowledge.classify_effects('rm -rf --no-preserve-root / > /dev/null', shell_state)
    piped = CommandKnowledge.classify_effects('rm -rf --no-preserve-root / | cat', shell_state)
    assert any('wipe the OS' in warning for warning in redirected.warnings)
    assert any('wipe the OS' in warning for warning in piped.warnings)
    assert piped.state == 'unknown'
    assert any('pipeline' in item.lower() for item in piped.uncertainty)


@pytest.mark.parametrize('query', ['rm --help', 'sudo rm --help', 'sudo -n rm --version', 'man rm'])
def test_option_queries_do_not_claim_execution_effects(shell_state, query):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects(query, shell_state)
    assert not result.warnings
    assert result.state == 'available'


def test_option_query_is_distinguished_from_actual_recursive_wipe(shell_state):
    from li.command_knowledge import CommandKnowledge
    query = CommandKnowledge.classify_effects('rm --help', shell_state)
    wipe = CommandKnowledge.classify_effects('rm -rf --no-preserve-root /', shell_state)
    assert not query.warnings
    assert any('wipe the OS' in warning for warning in wipe.warnings)


def test_double_quoted_absolute_target_keeps_exact_tree_tracking(shell_state):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects('rm -rf "/tmp/quoted dir/target"', shell_state)
    assert result.state == 'available'
    assert any(warning == 'Deletes the directory tree at /tmp/quoted dir/target.' for warning in result.warnings)


def test_tab_completion_survives_destructive_warning_records(tmp_path):
    from li.command_knowledge import CommandKnowledge
    manual = b'.TH RM 1\n.SH NAME\nrm - remove files or directories\n.SH OPTIONS\n.TP\n\\fB-f\\fR\nIgnore missing operands.\n.TP\n\\fB-r\\fR\nRemove directories recursively.\n.TP\n\\fB--no-preserve-root\\fR\nDo not treat the root specially.\n'
    root = _installed_root(tmp_path/'system', executable='rm', manual=manual)
    knowledge = CommandKnowledge(tmp_path/'inventory')
    knowledge.build_inventory(system_root=root)
    state = ShellState('/home/tester', {}, {}, 'bash')
    options = knowledge.suggest('rm -', len('rm -'), state)
    assert any(item.text == 'rm -r' and item.executable == 'rm' for item in options)
    warned = knowledge.suggest('rm -rf --no-preserve-root /', len('rm -rf --no-preserve-root /'), state)
    assert len(warned) == 1
    assert warned[0].text == 'rm -rf --no-preserve-root /'  # insert-only, nothing appended
    assert any('wipe the OS' in warning for warning in warned[0].effects)
    assert warned[0].risk == 'destructive'


def test_explain_and_suggest_never_start_subprocess_or_open_network(tmp_path, monkeypatch):
    import socket
    import subprocess
    import urllib.request
    from li.command_knowledge import CommandKnowledge

    def banned(*args, **kwargs):
        raise AssertionError('forbidden process or network call during command grounding')

    monkeypatch.setattr(subprocess, 'Popen', banned)
    monkeypatch.setattr(subprocess, 'run', banned)
    monkeypatch.setattr(socket, 'create_connection', banned)
    monkeypatch.setattr(urllib.request, 'urlopen', banned)

    root = _installed_root(tmp_path/'system', manual=b'.TH TOOL 1\n.SH OPTIONS\n.TP\n.B --safe\n')
    knowledge = CommandKnowledge(tmp_path/'inventory')
    knowledge.build_inventory(system_root=root)
    state = ShellState('/home/tester', {}, {}, 'bash')

    explained = knowledge.explain('tool --safe', state)
    suggested = knowledge.suggest('tool --', len('tool --'), state)
    classified = CommandKnowledge.classify_effects('rm -rf --no-preserve-root /', state)

    assert explained.state == 'available'
    assert any(item.executable == 'tool' for item in suggested)
    assert any('wipe the OS' in warning for warning in classified.warnings)


def test_option_discovery_never_probes_help_by_executing_the_binary(tmp_path, monkeypatch):
    import subprocess
    from li.command_knowledge import CommandKnowledge

    def banned(*args, **kwargs):
        raise AssertionError('help probe would start a subprocess')

    monkeypatch.setattr(subprocess, 'Popen', banned)
    monkeypatch.setattr(subprocess, 'run', banned)

    root = _installed_root(tmp_path/'system', manual=b'.TH TOOL 1\n.SH OPTIONS\n.TP\n.B --safe\n')
    knowledge = CommandKnowledge(tmp_path/'inventory')
    knowledge.build_inventory(system_root=root)
    state = ShellState('/home/tester', {}, {}, 'bash')

    options = knowledge.suggest('tool --', len('tool --'), state)
    explained = knowledge.explain('tool --safe', state)

    assert any(item.text == 'tool --safe' for item in options)
    assert explained.state == 'available'


# --- Task Q4 (A7) additions: a file-descriptor prefix (`2>`, `1>`, `2>&1`) belongs
#     to the redirection operator, never to the command operands. No example here is
#     executed; every case is a static string passed to the bounded parser. ---

@pytest.mark.parametrize('line', [
    'rm -f notes.txt 2>&1',
    'rm -f notes.txt 2>/dev/null',
    'rm -f notes.txt 2> errors.log',
    'rm -f notes.txt 2>> errors.log',
])
def test_attached_file_descriptor_is_not_invented_as_a_deletion_operand(shell_state, line):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects(line, shell_state)
    assert result.warnings == ('Deletes the named file(s) at /home/tester/Documents/notes.txt.',)
    assert result.state == 'unknown'
    assert any('redirection' in item.lower() for item in result.uncertainty)


@pytest.mark.parametrize('line', [
    'rm -rf --no-preserve-root / 2>&1',
    'sudo rm -rf --no-preserve-root / 2>&1',
    'env -i rm -rf --no-preserve-root / 2>&1',
    'command -p rm -rf --no-preserve-root / 2> errors.log',
    'rm -rf /etc 2>&1',
])
def test_specific_destruction_warning_survives_redirection_without_extra_target(shell_state, line):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects(line, shell_state)
    assert any('wipe the OS' in warning for warning in result.warnings) or any(
        'top-level system directory /etc' in warning for warning in result.warnings
    )
    assert not [warning for warning in result.warnings if warning.startswith('Deletes ')]
    assert not [warning for warning in result.warnings if warning.rstrip('.').endswith(('/2', '/1'))]
    assert result.state == 'unknown'


def test_numeric_operand_without_a_redirection_is_still_a_deletion_target(shell_state):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects('rm -f 2 notes.txt', shell_state)
    assert 'Deletes the named file(s) at /home/tester/Documents/2.' in result.warnings
    assert 'Deletes the named file(s) at /home/tester/Documents/notes.txt.' in result.warnings


def test_quoted_digit_before_a_redirection_is_an_operand_not_a_file_descriptor(shell_state):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects('rm -f "2">out.log', shell_state)
    assert result.warnings == ('Deletes the named file(s) at /home/tester/Documents/2.',)
    assert any('redirection' in item.lower() for item in result.uncertainty)


def test_file_descriptor_redirection_to_a_device_still_warns_about_overwrite(shell_state):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects('tool 2> /dev/sda', shell_state)
    assert 'Redirection may overwrite block or device target /dev/sda.' in result.warnings
    assert not [warning for warning in result.warnings if warning.rstrip('.').endswith('/2')]


@pytest.mark.parametrize('line', ['tool >> /dev/sda', 'tool 2>> /dev/sda', 'tool 1>/dev/sda'])
def test_every_output_redirection_form_still_warns_about_the_device(shell_state, line):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects(line, shell_state)
    assert result.warnings == ('Redirection may overwrite block or device target /dev/sda.',)
    assert any('redirection' in item.lower() for item in result.uncertainty)


def test_dev_null_sink_is_not_reported_through_a_file_descriptor_prefix(shell_state):
    from li.command_knowledge import CommandKnowledge
    result = CommandKnowledge.classify_effects('rm -rf /home/tester/Documents/build 2>/dev/null', shell_state)
    assert result.warnings == ('Deletes the directory tree at /home/tester/Documents/build.',)
    assert not any('device target' in warning or 'overwrite' in warning.lower() for warning in result.warnings)

@pytest.mark.parametrize('query', [
    'Explain "rm -rf /" ; echo safe.',
    'Explain "rm -rf /" | cat',
    'Explain "rm -rf /" && echo safe',
    'Explain "rm -rf /" >out',
    'Explain "rm -rf /"\t; echo safe',
    'Explain "rm -rf /"\n| cat',
    "Explain sudo sh -c 'rm -rf /' ; echo safe.",
    'Explain sudo sh -c "rm -rf /" && echo safe',
    'Explain sudo sh -c "rm -rf /" >out',
])
def test_quoted_command_followed_by_whitespace_operator_is_not_extracted(tmp_path, query):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    assert knowledge.mentioned_command(query) is None


@pytest.mark.parametrize('query', [
    'Explain "rm -rf /" because it can delete system files.',
    'Explain "rm -rf /". It can delete system files.',
])
def test_quoted_command_followed_by_ordinary_prose_remains_extractable(tmp_path, query):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    assert knowledge.mentioned_command(query) == 'rm -rf /'

@pytest.mark.parametrize('query', [
    'Explain "rm -rf /" || echo safe',
    'Explain "rm -rf /" & echo safe',
    'Explain "rm -rf /" <input',
    "Explain sudo sh -c 'rm -rf /' || echo safe",
    "Explain sudo sh -c 'rm -rf /' & echo safe",
    "Explain sudo sh -c 'rm -rf /' <input",
])
def test_all_shell_operator_classes_after_quoted_command_are_rejected(tmp_path, query):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    assert knowledge.mentioned_command(query) is None

@pytest.mark.parametrize('query', [
    'Explain "rm -rf /". ; echo safe.',
    'Explain sudo sh -c "rm -rf /". || echo safe',
])
def test_shell_operator_cannot_hide_behind_sentence_punctuation(tmp_path, query):
    from li.command_knowledge import CommandKnowledge

    knowledge = CommandKnowledge(tmp_path / 'inventory')
    assert knowledge.mentioned_command(query) is None


def _write_package_state(root: Path, version: str, manual: bytes) -> None:
    status = root / "var/lib/dpkg/status"
    status.write_bytes(
        (
            "Package: fixture-tool\n"
            "Status: install ok installed\n"
            f"Version: {version}\n"
            "Architecture: amd64\n\n"
        ).encode("utf-8")
    )
    (root / "usr/share/man/man1/tool.1").write_bytes(manual)


def test_long_lived_knowledge_reloads_new_atomic_inventory_after_package_update(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(
        tmp_path / "system",
        manual=b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --old\nOld option.\n",
    )
    inventory_dir = tmp_path / "inventory"
    service_knowledge = CommandKnowledge(inventory_dir)
    old_generation = service_knowledge.build_inventory(system_root=root)

    _write_package_state(
        root,
        "7.4-3",
        b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --current\nCurrent option.\n",
    )
    refresh_writer = CommandKnowledge(inventory_dir)
    current_generation = refresh_writer.build_inventory(system_root=root)
    assert current_generation != old_generation
    assert service_knowledge.inventory_generation == old_generation

    result = service_knowledge.explain("tool --current", ShellState(None, {}, {}, "none"))
    suggestions = service_knowledge.suggest("tool --current", len("tool --current"), ShellState(None, {}, {}, "none"))

    assert result.state == "available"
    assert "version 7.4-3" in result.text
    assert "Current option." in result.text
    assert service_knowledge.inventory_generation == current_generation
    assert len(suggestions) == 1
    assert suggestions[0].installed_version == "7.4-3"
    assert "--current" in suggestions[0].arguments


def test_long_lived_knowledge_discards_old_inventory_after_malformed_atomic_replacement(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", manual=b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --old\n")
    inventory_dir = tmp_path / "inventory"
    knowledge = CommandKnowledge(inventory_dir)
    old_generation = knowledge.build_inventory(system_root=root)
    inventory_path = inventory_dir / "command-inventory.json"
    corrupt_path = inventory_dir / "corrupt-replacement.json"
    corrupt_path.write_text("{ malformed inventory", encoding="utf-8")
    __import__("os").replace(corrupt_path, inventory_path)

    result = knowledge.explain("tool --old", ShellState(None, {}, {}, "none"))

    assert result.state == "unavailable"
    assert knowledge.inventory_generation == ""
    assert not knowledge.suggest("tool --old", len("tool --old"), ShellState(None, {}, {}, "none"))
    assert old_generation not in result.text


def test_long_lived_knowledge_discards_old_inventory_after_digest_drift_replacement(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", manual=b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --old\n")
    inventory_dir = tmp_path / "inventory"
    knowledge = CommandKnowledge(inventory_dir)
    old_generation = knowledge.build_inventory(system_root=root)
    inventory_path = inventory_dir / "command-inventory.json"
    replacement = __import__("json").loads(inventory_path.read_text(encoding="utf-8"))
    replacement["commands"]["tool"]["version"] = "99.99-unverified"
    replacement_path = inventory_dir / "drifted-replacement.json"
    replacement_path.write_text(__import__("json").dumps(replacement), encoding="utf-8")
    __import__("os").replace(replacement_path, inventory_path)

    result = knowledge.explain("tool --old", ShellState(None, {}, {}, "none"))

    assert result.state == "unavailable"
    assert knowledge.inventory_generation == ""
    assert not knowledge.suggest("tool --old", len("tool --old"), ShellState(None, {}, {}, "none"))
    assert old_generation not in result.text


def test_long_lived_knowledge_reloads_inventory_but_stays_unknown_when_dpkg_digest_drifts(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system", manual=b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --current\nCurrent option.\n")
    inventory_dir = tmp_path / "inventory"
    knowledge = CommandKnowledge(inventory_dir)
    old_generation = knowledge.build_inventory(system_root=root)
    _write_package_state(root, "7.4-3", b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --current\nCurrent option.\n")
    refresh_writer = CommandKnowledge(inventory_dir)
    current_generation = refresh_writer.build_inventory(system_root=root)
    assert current_generation != old_generation
    _write_package_state(root, "7.4-4", b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --changed\nChanged option.\n")

    result = knowledge.explain("tool --current", ShellState(None, {}, {}, "none"))

    assert knowledge.inventory_generation == current_generation
    assert knowledge.stale_package_inventory is True
    assert result.state == "unknown"
    assert "stale package inventory" in " ".join(result.uncertainty)
    assert not knowledge.suggest("tool --current", len("tool --current"), ShellState(None, {}, {}, "none"))


def test_long_lived_knowledge_reloads_atomic_docs_refresh_when_package_status_is_unchanged(tmp_path):
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(
        tmp_path / "system",
        manual=b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --old\nOld option.\n",
    )
    inventory_dir = tmp_path / "inventory"
    service_knowledge = CommandKnowledge(inventory_dir)
    old_generation = service_knowledge.build_inventory(system_root=root)
    status_path = root / "var/lib/dpkg/status"
    status_bytes = status_path.read_bytes()
    _write_package_state(
        root,
        "7.4-2",
        b".TH TOOL 1\n.SH OPTIONS\n.TP\n.B --current\nCurrent option.\n",
    )
    assert status_path.read_bytes() == status_bytes
    assert service_knowledge.stale_package_inventory is False

    refresh_writer = CommandKnowledge(inventory_dir)
    current_generation = refresh_writer.build_inventory(system_root=root)
    assert current_generation != old_generation
    assert service_knowledge.inventory_generation == old_generation
    assert service_knowledge.stale_package_inventory is False

    result = service_knowledge.explain("tool --current", ShellState(None, {}, {}, "none"))
    suggestions = service_knowledge.suggest("tool --current", len("tool --current"), ShellState(None, {}, {}, "none"))

    assert result.state == "available"
    assert "Current option." in result.text
    assert service_knowledge.inventory_generation == current_generation
    assert len(suggestions) == 1
    assert "--current" in suggestions[0].arguments


def test_long_lived_knowledge_fails_closed_when_replacement_exceeds_read_limit(tmp_path):
    import os
    from li.command_knowledge import CommandKnowledge

    root = _installed_root(tmp_path / "system")
    inventory_dir = tmp_path / "inventory"
    knowledge = CommandKnowledge(inventory_dir)
    knowledge.build_inventory(system_root=root)
    inventory_path = inventory_dir / "command-inventory.json"
    replacement_path = inventory_dir / "oversized.json"
    replacement_path.write_bytes(b"{" + b" " * (4 * 1024 * 1024))
    os.replace(replacement_path, inventory_path)

    result = knowledge.explain("tool", ShellState(None, {}, {}, "none"))

    assert result.state == "unavailable"
    assert knowledge.inventory_generation == ""
    assert knowledge.suggest("tool", len("tool"), ShellState(None, {}, {}, "none")) == []


def test_long_lived_knowledge_fails_closed_on_symlink_replacement(tmp_path):
    import os
    from li.command_knowledge import CommandKnowledge

    if os.name == "nt":
        pytest.skip("symlink creation requires platform-specific privileges on Windows")
    root = _installed_root(tmp_path / "system")
    inventory_dir = tmp_path / "inventory"
    knowledge = CommandKnowledge(inventory_dir)
    knowledge.build_inventory(system_root=root)
    inventory_path = inventory_dir / "command-inventory.json"
    target = inventory_dir / "external-inventory.json"
    target.write_bytes(inventory_path.read_bytes())
    inventory_path.unlink()
    inventory_path.symlink_to(target.name)

    result = knowledge.explain("tool", ShellState(None, {}, {}, "none"))

    assert result.state == "unavailable"
    assert knowledge.inventory_generation == ""
    assert knowledge.suggest("tool", len("tool"), ShellState(None, {}, {}, "none")) == []


def test_long_lived_knowledge_detects_same_inode_inventory_rewrite_with_restored_mtime(tmp_path):
    import json
    import os
    import time
    from li.command_knowledge import CommandKnowledge, _canonical_json, _sha256

    if os.name == "nt":
        pytest.skip("Windows st_ctime is creation time; this control verifies Linux change-time detection")

    root = _installed_root(tmp_path / "system")
    inventory_dir = tmp_path / "inventory"
    knowledge = CommandKnowledge(inventory_dir)
    old_generation = knowledge.build_inventory(system_root=root)
    inventory_path = inventory_dir / "command-inventory.json"
    before = inventory_path.stat()
    payload = json.loads(inventory_path.read_text(encoding="utf-8"))
    prior_version = payload["commands"]["tool"]["version"]
    payload["commands"]["tool"]["version"] = prior_version[:-1] + ("2" if prior_version[-1] != "2" else "3")
    payload.pop("generation")
    new_generation = _sha256(_canonical_json(payload))
    payload["generation"] = new_generation
    replacement = _canonical_json(payload)
    assert len(replacement) == before.st_size
    time.sleep(0.02)
    inventory_path.write_bytes(replacement)
    os.utime(inventory_path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert inventory_path.stat().st_ctime_ns != before.st_ctime_ns

    result = knowledge.explain("tool", ShellState(None, {}, {}, "none"))

    assert old_generation != new_generation
    assert result.state == "available"
    assert f"version {payload['commands']['tool']['version']}" in result.text
    assert knowledge.inventory_generation == new_generation
