from __future__ import annotations

import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import time

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "os_image" / "installed" / "herizon-assist.bash"
BASH = shutil.which("bash")


@pytest.mark.skipif(os.name == "nt", reason="run Bash syntax checks in the approved Linux test environment")
def test_binding_script_has_valid_bash_syntax():
    if not BASH:
        pytest.skip("Bash is unavailable on this test host")
    result = subprocess.run([BASH, "-n", str(SCRIPT)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(os.name == "nt", reason="run Bash checks in the approved Linux test environment")
def test_noninteractive_sourcing_leaves_prompt_and_bindings_untouched(tmp_path):
    if not BASH:
        pytest.skip("Bash is unavailable on this test host")
    command = (
        'PROMPT_COMMAND="preserved_command"; PS2="continuation> "; '
        'before=$(bind -m emacs-standard -p 2>/dev/null | grep -F "\\e[Z" || true); '
        f'source {str(SCRIPT)!r}; '
        'after=$(bind -m emacs-standard -p 2>/dev/null | grep -F "\\e[Z" || true); '
        '[[ $PROMPT_COMMAND == preserved_command && $PS2 == "continuation> " && $before == $after ]]'
    )
    result = subprocess.run([BASH, "--noprofile", "--norc", "-c", command], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(os.name == "nt", reason="interactive Bash fallback checks run in the approved Linux test environment")
def test_preexisting_debug_trap_is_left_untouched():
    if not BASH:
        pytest.skip("Bash is unavailable on this test host")
    command = (
        "trap ':' DEBUG; PS2='ORIGINAL> '; trap -p DEBUG; "
        f"source {str(SCRIPT)!r}; "
        "printf 'installed=%s ps0=%s ps2=%s\\n' \"${_HERIZON_ASSIST_INSTALLED-absent}\" \"$PS0\" \"$PS2\"; trap -p DEBUG"
    )
    result = subprocess.run([BASH, "--noprofile", "--norc", "-i", "-c", command], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert "installed=1 ps0=${_HERIZON_ASSIST_IN_COMMAND=} ps2=${_HERIZON_ASSIST_PS2_ACTIVE=}ORIGINAL> " in result.stdout
    assert result.stdout.count("trap -- ':' DEBUG") == 2


@pytest.mark.skipif(os.name == "nt", reason="interactive Bash fallback checks run in the approved Linux test environment")
def test_disable_restores_scalar_prompt_and_unset_ps0_idempotently():
    if not BASH:
        pytest.skip("Bash is unavailable on this test host")
    command = (
        "PROMPT_COMMAND=':; test -n x'; unset PS0 PS2; "
        f"source {str(SCRIPT)!r}; source {str(SCRIPT)!r}; herizon_assist_disable; herizon_assist_disable; "
        "declare -p PROMPT_COMMAND; [[ ! ${PS0+x} && ! ${PS2+x} && -z ${_HERIZON_ASSIST_INSTALLED-} ]]"
    )
    result = subprocess.run([BASH, "--noprofile", "--norc", "-i", "-c", command], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert 'declare -- PROMPT_COMMAND=":; test -n x"' in result.stdout


@pytest.mark.skipif(os.name == "nt", reason="interactive PTY checks run on Linux")
@pytest.mark.parametrize("reply", ["selected", "cancelled", "unknown", "offline"])
@pytest.mark.parametrize("locale_mode", ["utf8", "C"])
def test_readline_only_inserts_explicit_selection_and_other_results_preserve_line(tmp_path, reply, locale_mode):
    import pty

    if not BASH:
        pytest.skip("Bash is unavailable on this host")
    source = Path(__file__).resolve().parents[1]
    helper = SCRIPT
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    input_capture = tmp_path / "stdin-bytes"
    argv_capture = tmp_path / "argv-bytes"
    line_capture = tmp_path / "readline-state"
    sentinel = tmp_path / "must-not-execute"
    selected = f"touch café {sentinel}"
    import base64

    encoded = base64.b64encode(selected.encode()).decode()
    fake_cli = bin_dir / "herizon"
    fake_reply = (
        f"printf 'selected\\t{encoded}\\t{len(selected)}\\t{len(selected.encode())}\\n'\n"
        if reply == "selected" else "exit 1\n" if reply == "offline" else f"printf '{reply}\\n'\n"
    )
    fake_cli.write_text(
        "#!/bin/bash\n"
        "printf '%s\\n' \"$@\" > \"$ASSIST_ARGV_CAPTURE\"\n"
        "cat > \"$ASSIST_INPUT_CAPTURE\"\n" + fake_reply,
        encoding="utf-8",
    )
    fake_cli.chmod(0o755)
    rcfile = tmp_path / "bashrc"
    rcfile.write_text(
        "set +o history\n"
        "HISTFILE=/dev/null\n"
        "PS1='READY> '\n"
        "PS2='CONT> '\n"
        "_test_readline_capture() { printf '%s\\0%s' \"$READLINE_LINE\" \"$READLINE_POINT\" > \"$ASSIST_STATE_CAPTURE\"; }\n"
        "bind -x '\"\\C-x\\C-v\": _test_readline_capture'\n"
        f"source {str(helper)!r}\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env.update({
        "PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""),
        "ASSIST_INPUT_CAPTURE": str(input_capture),
        "ASSIST_ARGV_CAPTURE": str(argv_capture),
        "ASSIST_STATE_CAPTURE": str(line_capture),
        "SENTINEL_PATH": str(sentinel),
    })
    if locale_mode == "C":
        env["LC_ALL"] = "C"
    pid, master = pty.fork()
    if pid == 0:
        os.execvpe(BASH, [BASH, "--noprofile", "--rcfile", str(rcfile), "-i"], env)

    def read_until(needle: bytes, timeout: float = 8.0) -> bytes:
        seen = bytearray()
        deadline = time.monotonic() + timeout
        while needle not in seen and time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], .1)
            if ready:
                try:
                    seen.extend(os.read(master, 8192))
                except OSError:
                    break
        assert needle in seen, bytes(seen[-1000:])
        return bytes(seen)

    try:
        read_until(b"READY> ")
        current_line = "echo café"
        os.write(master, current_line.encode("utf-8"))
        time.sleep(.1)
        os.write(master, b"\x1b[Z")
        read_until(b"READY> ") if False else None
        os.write(master, b"\x18\x16")
        deadline = time.monotonic() + 8.0
        while not line_capture.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        assert line_capture.exists()
        line_bytes, cursor_bytes = line_capture.read_bytes().split(b"\0", 1)
        if reply == "selected":
            assert line_bytes.decode("utf-8") == selected
            expected_point = len(selected) if locale_mode == "utf8" else len(selected.encode("utf-8"))
            assert int(cursor_bytes) == expected_point
        else:
            assert line_bytes.decode("utf-8") == current_line
            expected_point = len(current_line) if locale_mode == "utf8" else len(current_line.encode("utf-8"))
            assert int(cursor_bytes) == expected_point
        assert input_capture.read_bytes() == current_line.encode("utf-8")
        assert "echo café" not in argv_capture.read_text(encoding="utf-8")
        captured_argv = argv_capture.read_text(encoding="utf-8")
        assert "--cursor-bytes" in captured_argv
        assert captured_argv.splitlines()[-1] == "10"
        assert not sentinel.exists()
        os.write(master, b"\x03")
        read_until(b"READY> ")
        os.write(master, b"exit\n")
    finally:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        os.close(master)
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass


@pytest.mark.skipif(os.name == "nt", reason="interactive PTY checks run on Linux")
def test_heredoc_and_hidden_read_prompts_do_not_call_the_chooser(tmp_path):
    import pty

    if not BASH:
        pytest.skip("Bash is unavailable on this host")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "chooser-calls"
    fake_cli = bin_dir / "herizon"
    fake_cli.write_text(
        "#!/bin/bash\n"
        "printf x >> \"$ASSIST_CALLS\"\n"
        "cat >/dev/null\n"
        "printf 'cancelled\\n'\n",
        encoding="utf-8",
    )
    fake_cli.chmod(0o755)
    rcfile = tmp_path / "bashrc"
    rcfile.write_text(
        "set +o history\nHISTFILE=/dev/null\nPS1='READY> '\nPS2='CONT> '\n"
        f"source {str(SCRIPT)!r}\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env.update({"PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""), "ASSIST_CALLS": str(calls)})
    pid, master = pty.fork()
    if pid == 0:
        os.execvpe(BASH, [BASH, "--noprofile", "--rcfile", str(rcfile), "-i"], env)

    def read_until(needle: bytes, timeout: float = 8.0) -> bytes:
        import select

        seen = bytearray()
        deadline = time.monotonic() + timeout
        while needle not in seen and time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], .1)
            if ready:
                try:
                    seen.extend(os.read(master, 8192))
                except OSError:
                    break
        assert needle in seen, bytes(seen[-1000:])
        return bytes(seen)

    def assert_no_chooser_call():
        time.sleep(.15)
        assert not calls.exists() or calls.read_bytes() == b""

    try:
        read_until(b"READY> ")
        os.write(master, b"cat <<EOF\n")
        continuation_output = read_until(b"CONT> ")
        assert b"1CONT> " not in continuation_output
        os.write(master, b"\x1b[Z")
        assert_no_chooser_call()
        os.write(master, b"fixture\nEOF\n")
        read_until(b"READY> ")
        assert_no_chooser_call()

        os.write(master, b"read -er -p 'READ> ' value\n")
        hidden_read_output = read_until(b"READ> ")
        assert b"1READ> " not in hidden_read_output
        os.write(master, b"\x1b[Z")
        assert_no_chooser_call()
        os.write(master, b"fixture\n")
        read_until(b"READY> ")
        assert_no_chooser_call()

        os.write(master, b"read -s -p 'PASS> ' value\n")
        read_until(b"PASS> ")
        os.write(master, b"\x1b[Zfixture\n")
        read_until(b"READY> ")
        assert_no_chooser_call()

        os.write(master, b"echo ordinary\x1b[Z")
        deadline = time.monotonic() + 8.0
        while (not calls.exists() or len(calls.read_bytes()) < 1) and time.monotonic() < deadline:
            time.sleep(.05)
        assert calls.read_bytes() == b"x"
        os.write(master, b"\x03")
        read_until(b"READY> ")
        os.write(master, b"exit\n")
    finally:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        os.close(master)
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass


@pytest.mark.skipif(os.name == "nt", reason="interactive PTY checks run on Linux")
def test_disable_restores_prompt_array_ps2_debug_and_existing_shift_tab_binding(tmp_path):
    import pty

    if not BASH:
        pytest.skip("Bash is unavailable on this host")
    state = tmp_path / "restored-state"
    original_key = tmp_path / "original-key-fired"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_cli = bin_dir / "herizon"
    fake_cli.write_text("#!/bin/bash\ncat >/dev/null\nprintf 'cancelled\\n'\n", encoding="utf-8")
    fake_cli.chmod(0o755)
    rcfile = tmp_path / "bashrc"
    rcfile.write_text(
        "set +o history\nHISTFILE=/dev/null\nPS1='READY> '\nPS0='ORIGINAL-PS0 '\nPS2='ORIGINAL> '\n"
        "first_prompt() { :; }\nsecond_prompt() { :; }\n"
        "PROMPT_COMMAND=(first_prompt second_prompt)\n"
        f"_original_shift_tab() {{ printf original > {str(original_key)!r}; }}\n"
        "_capture_restored() { { declare -p PROMPT_COMMAND; declare -p PS0; declare -p PS2; trap -p DEBUG; bind -m emacs-standard -X; } > \"$ASSIST_RESTORED_STATE\"; }\n"
        "_disable_and_capture() { herizon_assist_disable; _capture_restored; }\n"
        "bind -x '\"\\e[Z\":_original_shift_tab'\n"
        "bind -x '\"\\C-x\\C-d\":_disable_and_capture'\n"
        f"source {str(SCRIPT)!r}\nsource {str(SCRIPT)!r}\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env.update({"PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""), "ASSIST_RESTORED_STATE": str(state)})
    pid, master = pty.fork()
    if pid == 0:
        os.execvpe(BASH, [BASH, "--noprofile", "--rcfile", str(rcfile), "-i"], env)

    def read_until(needle: bytes, timeout: float = 8.0) -> bytes:
        seen = bytearray()
        deadline = time.monotonic() + timeout
        while needle not in seen and time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], .1)
            if ready:
                try:
                    seen.extend(os.read(master, 8192))
                except OSError:
                    break
        assert needle in seen, bytes(seen[-1000:])
        return bytes(seen)

    try:
        read_until(b"READY> ")
        os.write(master, b"\x18\x04")
        deadline = time.monotonic() + 5
        while not state.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        assert state.exists()
        restored = state.read_text(encoding="utf-8")
        assert "declare -a PROMPT_COMMAND=([0]=\"first_prompt\" [1]=\"second_prompt\")" in restored
        assert 'declare -- PS0="ORIGINAL-PS0 "' in restored
        assert 'declare -- PS2="ORIGINAL> "' in restored
        assert "_herizon_assist_debug_guard" not in restored
        os.write(master, b"\x1b[Z")
        deadline = time.monotonic() + 5
        while not original_key.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        assert original_key.exists(), "pre-existing Shift+Tab callback did not return after disable"
        os.write(master, b"\x03")
        read_until(b"READY> ")
        os.write(master, b"exit\n")
    finally:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        os.close(master)
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
