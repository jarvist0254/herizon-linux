"""Passive, installed-source command knowledge and bounded shell-risk analysis.

This module reads package metadata and installed files only. It never starts a
command, asks an executable for ``--help``, or evaluates shell input.
"""
from __future__ import annotations

import gzip
import functools
import hashlib
import io
import json
import lzma
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import threading

from li.os_assistance_protocol import Explanation, ShellState, Suggestion


_SCHEMA = 1
_INVENTORY_READ_LIMIT = 4 * 1024 * 1024
_FINGERPRINT_UNSET = object()
_MAN_RE = re.compile(r"^/usr/share/man/.*\.[0-9][A-Za-z0-9]*(?:\.(?:gz|xz))?$", re.I)
_FLAG_RE = re.compile(r"(?<![\w/])(?:--?[A-Za-z][A-Za-z0-9-]*)")
_NAME_RE = re.compile(r"^[A-Za-z0-9_.+-]+$")
_META = set("|&;<>*")
# Top-level directories whose recursive removal can make the installed OS unbootable.
_SYSTEM_TOP_LEVEL = frozenset({"bin", "boot", "dev", "etc", "lib", "lib64", "sbin", "usr", "var"})


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _refresh_locked(method):
    """Serialize a query with inventory replacement and refresh before reading it."""
    @functools.wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._lock:
            self._refresh_if_changed()
            return method(self, *args, **kwargs)
    return wrapped


def _serialized(method):
    """Serialize a writer or loader with queries using the same instance."""
    @functools.wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapped


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=True).relative_to(root.resolve(strict=True))
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def _status_packages(path: Path) -> dict[str, dict[str, str]]:
    packages: dict[str, dict[str, str]] = {}
    try:
        raw = path.read_text(encoding="utf-8", errors="strict")
    except (OSError, UnicodeError):
        return packages
    for block in re.split(r"\n\s*\n", raw):
        fields: dict[str, str] = {}
        for line in block.splitlines():
            if line[:1].isspace() or ":" not in line:
                continue
            key, value = line.split(":", 1)
            fields.setdefault(key, value.strip())
        name, version = fields.get("Package", ""), fields.get("Version", "")
        if name and version and fields.get("Status") == "install ok installed":
            packages[name] = {"version": version, "architecture": fields.get("Architecture", "")}
    return packages


def _read_list_file(path: Path) -> tuple[str, ...]:
    try:
        return tuple(line.strip() for line in path.read_text(encoding="utf-8", errors="strict").splitlines() if line.strip().startswith("/"))
    except (OSError, UnicodeError):
        return ()


def _manual_bytes(raw_path: Path, expected_digest: str) -> bytes:
    # Hash the bytes actually quoted, rather than trusting an earlier path check.
    with raw_path.open('rb') as source:
        data = source.read(4 * 1024 * 1024 + 1)
    if len(data) > 4 * 1024 * 1024 or _sha256(data) != expected_digest:
        raise ValueError('Installed documentation changed or exceeded the read limit')
    if raw_path.name.endswith('.gz'):
        reader = gzip.GzipFile(fileobj=io.BytesIO(data))
    elif raw_path.name.endswith('.xz'):
        reader = lzma.LZMAFile(io.BytesIO(data))
    else:
        reader = io.BytesIO(data)
    with reader:
        plain = reader.read(1024 * 1024 + 1)
    if len(plain) > 1024 * 1024:
        raise ValueError('Installed documentation exceeded the decoded read limit')
    return plain


def _manual_options(raw: bytes) -> set[str]:
    """Extract roff option terms, including help2man's inline font escapes."""
    text = raw.decode("utf-8", errors="replace")
    options: set[str] = set()
    in_options = False
    expect_term = False
    for line in text.splitlines():
        section = re.match(r"^\.SH\s+\"?([^\"]+)", line, flags=re.I)
        if section:
            heading = section.group(1).strip().upper()
            in_options = 'OPTION' in heading or heading == 'DESCRIPTION'
            expect_term = False
            continue
        if not in_options:
            continue
        if line.startswith(".TP") or line.startswith(".IP"):
            expect_term = True
            continue
        if expect_term and (not line.startswith('.') or line.startswith((".B ", ".BR ", ".BI ", ".RB ", ".RI "))):
            options.update(_FLAG_RE.findall(_plain_roff(line)))
            expect_term = False
    return options


def _plain_roff(line: str) -> str:
    if line.startswith('.\\"') or line.startswith('\\"'):
        return ''
    line = re.sub(r'^\.(?:B[IR]?|R[IB]?|I[BR]?)\s+', '', line)
    if line.startswith('.'):
        return ''
    line = re.sub(r'\\f(?:\[[^\]]*\]|\([^\s]{2}|[A-Za-z0-9])', '', line)
    return line.replace(r'\-', '-').replace(r'\&', '').replace('"', '').strip()


def _resolved_options(arguments: list[str], documented: set[str]) -> tuple[list[str], list[str]]:
    verified, unknown = [], []
    for argument in arguments:
        if not argument.startswith('-') or argument == '--':
            continue
        if argument in documented:
            verified.append(argument)
        elif re.fullmatch(r'-[A-Za-z]{2,}', argument) and all('-'+char in documented for char in argument[1:]):
            verified.extend('-'+char for char in argument[1:])
        else:
            unknown.append(argument)
    return verified, unknown


def _manual_summary(raw: bytes, requested_options: list[str]) -> str:
    """Quote bounded NAME/option text; never interpret it as instructions."""
    lines = raw.decode('utf-8', errors='replace').splitlines()
    sections: dict[str, list[str]] = {}
    section = ''
    for line in lines:
        heading = re.match(r'^\.SH\s+"?([A-Za-z ]+)', line)
        if heading:
            section = heading.group(1).strip().upper()
            sections.setdefault(section, [])
        elif section:
            sections[section].append(line)
    summary = ' '.join(filter(None, (_plain_roff(x) for x in sections.get('NAME', ()))))[:400]
    descriptions = []
    option_lines = sections.get('OPTIONS', []) + sections.get('DESCRIPTION', [])
    for requested in requested_options:
        for index, line in enumerate(option_lines):
            if requested not in _FLAG_RE.findall(_plain_roff(line)):
                continue
            text = []
            for following in option_lines[index+1:index+12]:
                if following.startswith(('.TP', '.IP', '.SH')):
                    break
                plain = _plain_roff(following)
                if plain:
                    text.append(plain)
            if text:
                descriptions.append(requested + ': ' + ' '.join(text)[:300])
            break
    return '\n'.join([summary, *descriptions]).strip()[:1600]


def _tokenize(line: str) -> tuple[list[tuple[str, bool, bool]], tuple[str, ...]]:
    """Return (value, quoted, operator) tokens without evaluating shell syntax."""
    tokens: list[tuple[str, bool, bool]] = []
    uncertainty: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    had_quote = False
    escaped = False
    i = 0

    def flush() -> None:
        nonlocal buf, had_quote
        if buf or had_quote:
            tokens.append(("".join(buf), had_quote, False))
            buf, had_quote = [], False

    def skip_substitution(start: int) -> int:
        depth, active_quote, escaped_local = 1, None, False
        index = start + 2
        while index < len(line):
            current = line[index]
            if escaped_local:
                escaped_local = False
            elif current == "\\" and active_quote != "'":
                escaped_local = True
            elif active_quote:
                if current == active_quote:
                    active_quote = None
            elif current in "'\"":
                active_quote = current
            elif current == "(":
                depth += 1
            elif current == ")":
                depth -= 1
                if depth == 0:
                    return index + 1
            index += 1
        return len(line)

    while i < len(line):
        char = line[i]
        if escaped:
            buf.append(char)
            escaped = False
            i += 1
            continue
        if quote == "'":
            if char == "'":
                quote = None
            else:
                buf.append(char)
            i += 1
            continue
        if quote == '"':
            if char == '"':
                quote = None
                i += 1
                continue
            if line.startswith("$(", i):
                uncertainty.append("command substitution is not evaluated")
                buf.append("$()")
                i = skip_substitution(i)
                continue
            if char == "\\" and i + 1 < len(line) and line[i + 1] in '$`"\\':
                escaped = True
                i += 1
                continue
            if char == "$":
                uncertainty.append("variable or command substitution inside double quotes")
            if char == "`":
                uncertainty.append("command substitution is not evaluated")
            buf.append(char)
            i += 1
            continue
        if char in "'\"":
            quote = char
            had_quote = True
            i += 1
            continue
        if char == "\\":
            escaped = True
            i += 1
            continue
        if line.startswith("$(", i):
            uncertainty.append("command substitution is not evaluated")
            buf.append("$()")
            i = skip_substitution(i)
            continue
        if char == "`":
            uncertainty.append("command substitution is not evaluated")
            end = i + 1
            escaped_local = False
            while end < len(line):
                if line[end] == "`" and not escaped_local:
                    end += 1
                    break
                escaped_local = line[end] == "\\" and not escaped_local
                if line[end] != "\\":
                    escaped_local = False
                end += 1
            buf.append("`opaque`")
            i = end
            continue
        if char.isspace():
            flush()
            i += 1
            continue
        if char == "$":
            uncertainty.append("variable or command substitution is not expanded")
        if char == "`":
            uncertainty.append("command substitution is not evaluated")
        if char in "*?[":
            uncertainty.append("unquoted glob may match multiple targets")
        if char in "|&;<>()":
            descriptor = "".join(buf)
            # A digit run attached directly to a redirection operator selects the
            # file descriptor ("2>&1", "1>log"); it is never a command operand.
            attached = bool(descriptor) and not had_quote and char in "<>" and descriptor.isascii() and descriptor.isdigit()
            if attached:
                buf = []
            else:
                flush()
            op = char
            if i + 1 < len(line) and line[i:i + 2] in {"||", "&&", ">>", "<<", "2>"}:
                op = line[i:i + 2]
                i += 1
            if attached:
                op = descriptor + op
            tokens.append((op, False, True))
            if op in {"|", "||", "&&", ";"}:
                uncertainty.append("pipeline or command list has multiple effects")
            elif op.lstrip("0123456789") in {">", ">>", "<", "<<", "2>"}:
                uncertainty.append("redirection effect requires review")
            else:
                uncertainty.append("shell grouping or substitution is not evaluated")
            i += 1
            continue
        buf.append(char)
        i += 1
    if escaped:
        uncertainty.append("line ends with an incomplete escape")
    if quote:
        uncertainty.append("quoted argument is incomplete")
    flush()
    return tokens, tuple(dict.fromkeys(uncertainty))


def _absolute_target(value: str, cwd: str | None) -> str | None:
    if not value or value.startswith("~") or "$" in value or "`" in value:
        return None
    if value.startswith("/"):
        return '/' + posixpath.normpath(value).lstrip('/')
    if cwd is None or not cwd.startswith("/"):
        return None
    return posixpath.normpath(posixpath.join(cwd, value))


def _command_words(tokens: list[tuple[str, bool, bool]]) -> list[list[tuple[str, bool, bool]]]:
    commands: list[list[tuple[str, bool, bool]]] = [[]]
    for token in tokens:
        value, _, operator = token
        if operator and value in {"|", "||", "&&", ";"}:
            if commands[-1]:
                commands.append([])
        elif operator:
            # Keep redirection target and operator available to effect analysis.
            commands[-1].append(token)
        else:
            commands[-1].append(token)
    return [command for command in commands if command]


def _command_arguments(command: list[tuple[str, bool, bool]]) -> list[str]:
    """Words before the first redirection operator; redirection targets are not operands."""
    arguments: list[str] = []
    for value, _, operator in command:
        if operator:
            if value.lstrip("0123456789") in {">", ">>", "<", "<<", "2>"}:
                break
            continue
        arguments.append(value)
    return arguments


def _peel_execution_wrappers(name: str, args: list[str]) -> tuple[str, list[str], tuple[str, ...]]:
    """Resolve only documented, literal execution forms without running them.

    Query modes, shell/string modes and changed execution roots stay unresolved.
    In particular, a wrapper option's value must not become the command name.
    """
    wrappers = {"sudo", "doas", "pkexec", "env", "command", "builtin"}
    args = list(args)
    while name.rsplit("/", 1)[-1] in wrappers:
        wrapper = name.rsplit("/", 1)[-1]

        def unresolved(reason: str) -> tuple[str, list[str], tuple[str, ...]]:
            return "", [], (f"{wrapper} wrapper {reason}",)

        if name != wrapper and (
            wrapper in {"command", "builtin"}
            or name not in {f"/usr/bin/{wrapper}", f"/bin/{wrapper}"}
        ):
            return unresolved("executable path is not a supported standard wrapper")
        if wrapper == "builtin":
            return unresolved("requires a verified shell builtin, not an external program")
        short_values = {
            "sudo": set("ugpChrtT"),
            "doas": {"u"}, "env": {"u"}, "command": set(), "pkexec": set(),
        }[wrapper]
        short_flags = {
            "sudo": set("ABbEHnPSk"), "doas": {"n"}, "env": {"i", "v"},
            "command": {"p"}, "pkexec": set(),
        }[wrapper]
        long_values = {
            "sudo": {"--user", "--group", "--prompt", "--close-from", "--host", "--role", "--type", "--command-timeout"},
            "doas": set(), "env": {"--unset"}, "command": set(), "pkexec": {"--user"},
        }[wrapper]
        long_flags = {
            "sudo": {"--askpass", "--background", "--preserve-env", "--set-home", "--non-interactive", "--preserve-groups", "--stdin", "--reset-timestamp"},
            "doas": set(), "env": {"--ignore-environment", "--debug"},
            "command": set(), "pkexec": {"--disable-internal-agent"},
        }[wrapper]
        while args and args[0].startswith("-") and args[0] != "-":
            option = args.pop(0)
            if option == "--":
                break
            if option.startswith("--"):
                flag, separator, value = option.partition("=")
                if flag in long_values:
                    if not separator:
                        if not args:
                            return unresolved(f"option {flag} has no value")
                        args.pop(0)
                    continue
                if flag in long_flags and (not separator or (wrapper == "sudo" and flag == "--preserve-env")):
                    continue
                return unresolved(f"option {flag} is not a supported execution form")
            letters = option[1:]
            for index, letter in enumerate(letters):
                if letter in short_flags:
                    continue
                if letter in short_values:
                    if index == len(letters) - 1:
                        if not args:
                            return unresolved(f"option -{letter} has no value")
                        args.pop(0)
                    break
                return unresolved(f"option -{letter} is not a supported execution form")
        # GNU env stops parsing options at the first assignment operand.
        # A later '--' is a program name, rather than another option delimiter.
        if wrapper in {"env", "sudo"}:
            while args and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", args[0]):
                args.pop(0)
        if not args:
            return unresolved("has no statically resolved command")
        name, args = args[0], args[1:]
    return name, args, ()


_STATIC_SHELL_C_NAMES = {"sh", "bash", "dash"}
_OTHER_SHELL_NAMES = {"ash", "csh", "fish", "hush", "ksh", "mksh", "tcsh", "zsh"}
_STATIC_SHELL_C_PATHS = {
    "/bin/sh", "/usr/bin/sh", "/bin/bash", "/usr/bin/bash", "/bin/dash", "/usr/bin/dash",
}
_MAX_SHELL_C_DEPTH = 3
_MAX_SHELL_C_BYTES = 4096
_SHELL_CONTROL_WORDS = {
    "if", "then", "elif", "else", "fi", "for", "while", "until", "case",
    "esac", "do", "done", "select", "function",
}
_SHELL_INDIRECT_WORDS = {"eval", "exec", "source", "."}


def _nested_shell_c_effects(name: str, args: list[str], shell_state: ShellState, depth: int) -> Explanation | None:
    """Analyze only a bounded literal shell -c payload; never evaluate it."""
    basename = name.rsplit("/", 1)[-1]
    caution = "Shell -c effects are not fully resolved; review before running."

    def unresolved(reason: str) -> Explanation:
        return Explanation("unknown", caution, (), (caution,), (reason,))

    if basename not in _STATIC_SHELL_C_NAMES:
        applet = args[0].rsplit("/", 1)[-1] if basename == "busybox" and args else ""
        if basename in _OTHER_SHELL_NAMES:
            return unresolved("shell interpreter is outside the supported static set")
        if basename == "busybox" and applet in _STATIC_SHELL_C_NAMES | _OTHER_SHELL_NAMES:
            return unresolved("busybox shell applet is outside the supported static set")
        return None

    if name not in _STATIC_SHELL_C_NAMES and name not in _STATIC_SHELL_C_PATHS:
        return unresolved("shell executable path is outside the supported fixed set")
    if depth >= _MAX_SHELL_C_DEPTH:
        return unresolved("shell -c nesting exceeds the static analysis depth limit")
    if len(args) != 2 or args[0] != "-c":
        return unresolved("shell invocation is not the supported literal -c form")
    script = args[1]
    try:
        script_bytes = script.encode("utf-8", errors="strict")
    except UnicodeError:
        return unresolved("shell -c command string is not valid UTF-8")
    if not script_bytes or len(script_bytes) > _MAX_SHELL_C_BYTES:
        return unresolved("shell -c command string is empty or exceeds the analysis bound")

    nested_tokens, lexical_uncertainty = _tokenize(script)
    nested_words = _command_words(nested_tokens)
    dynamic = any("$" in value or "`" in value for value, _, operator in nested_tokens if not operator)
    control_flow = False
    for command in nested_words:
        argv = _command_arguments(command)
        if not argv:
            continue
        nested_name, nested_args, wrapper_reasons = _peel_execution_wrappers(argv[0], argv[1:])
        nested_base = nested_name.rsplit("/", 1)[-1].lower()
        if wrapper_reasons or nested_base in _SHELL_CONTROL_WORDS | _SHELL_INDIRECT_WORDS:
            control_flow = True
            break
    nested = _effect_explanation(script, shell_state, _shell_depth=depth + 1)
    uncertainty = list(nested.uncertainty)
    for reason in lexical_uncertainty:
        if reason not in uncertainty:
            uncertainty.append(reason)
    if dynamic:
        reason = "shell -c command string contains expansion or substitution that is not evaluated"
        if reason not in uncertainty:
            uncertainty.append(reason)
    if control_flow:
        reason = "shell -c control flow or indirect execution is not statically evaluated"
        if reason not in uncertainty:
            uncertainty.append(reason)
    warnings = list(nested.warnings)
    if uncertainty and not any(caution == warning for warning in warnings):
        warnings.append(caution)
    state = "unknown" if uncertainty else nested.state
    summary = "; ".join(warnings) if warnings else nested.text
    return Explanation(state, summary, nested.sources, tuple(dict.fromkeys(warnings)), tuple(dict.fromkeys(uncertainty)))


def _effect_explanation(line: str, shell_state: ShellState, *, _shell_depth: int = 0) -> Explanation:
    tokens, uncertainty = _tokenize(line)
    warnings: list[str] = []
    command_sets = _command_words(tokens)
    if not tokens:
        return Explanation("unknown", "No command is present.", (), (), ("empty command line",))

    for command in command_sets:
        words = _command_arguments(command)
        if not words:
            continue
        name, args = words[0], words[1:]
        if name in shell_state.functions:
            uncertainty = tuple(dict.fromkeys(uncertainty + (f"function {name!r} body is not analyzed",)))
            continue
        seen: set[str] = set()
        while name in shell_state.aliases:
            if name in seen:
                uncertainty = tuple(dict.fromkeys(uncertainty + ("alias cycle is not expanded",)))
                break
            seen.add(name)
            alias_tokens, alias_uncertainty = _tokenize(shell_state.aliases[name])
            alias_words = [value for value, _, op in alias_tokens if not op]
            if alias_uncertainty or len(alias_words) != sum(not op for _, _, op in alias_tokens) or not alias_words:
                uncertainty = tuple(dict.fromkeys(uncertainty + ("alias contains unsupported shell syntax",)))
                break
            name, args = alias_words[0], alias_words[1:] + args
        name, args, wrapper_uncertainty = _peel_execution_wrappers(name, args)
        uncertainty = tuple(dict.fromkeys(uncertainty + wrapper_uncertainty))
        if not name:
            continue
        shell_effects = _nested_shell_c_effects(name, args, shell_state, _shell_depth)
        if shell_effects is not None:
            warnings.extend(shell_effects.warnings)
            uncertainty = tuple(dict.fromkeys(uncertainty + shell_effects.uncertainty))
            continue
        low_name = name.rsplit("/", 1)[-1]
        recursive = False
        preserve_root = True
        if low_name == "rm":
            operands: list[str] = []
            options = True
            for arg in args:
                if options and arg == "--":
                    options = False
                elif options and arg.startswith("--"):
                    if arg == "--no-preserve-root":
                        preserve_root = False
                    elif arg in {"--preserve-root", "--preserve-root=all"}:
                        preserve_root = True
                    elif arg == "--recursive":
                        recursive = True
                elif options and arg.startswith("-") and arg != "-":
                    recursive = recursive or "r" in arg or "R" in arg
                    if "f" not in arg and "i" not in arg:
                        pass
                else:
                    operands.append(arg)
            for operand in operands:
                target = _absolute_target(operand, shell_state.cwd)
                if target is None:
                    uncertainty = tuple(dict.fromkeys(uncertainty + ("deletion target is unresolved",)))
                    continue
                if recursive and target == "/":
                    if preserve_root:
                        warnings.append("Recursive deletion targets the OS root; standard root preservation may refuse it.")
                    else:
                        warnings.append("This can wipe the OS! Recursive deletion disables root preservation.")
                elif recursive and target.lstrip("/") in _SYSTEM_TOP_LEVEL:
                    warnings.append(f"Recursive deletion would remove the top-level system directory {target}; the OS may become unbootable.")
                else:
                    warnings.append(f"Deletes {'the directory tree' if recursive else 'the named file(s)'} at {target}.")
        elif low_name in {"mkfs", "fdisk", "sfdisk", "parted", "wipefs", "sgdisk", "dd"} or low_name.startswith("mkfs."):
            target = next((arg.split("=", 1)[1] for arg in args if arg.startswith("of=")), None)
            target = target or next((arg for arg in args if arg.startswith("/dev/")), None)
            if target:
                warnings.append(f"Destructive disk or filesystem operation may modify {target}.")
            else:
                warnings.append("Destructive disk or filesystem operation; target is not resolved.")
        elif low_name in {"chown", "chmod", "chgrp"} and any(arg == '--recursive' or (arg.startswith('-') and not arg.startswith('--') and 'R' in arg) for arg in args):
            target = next((arg for arg in reversed(args) if not arg.startswith("-")), None)
            resolved = _absolute_target(target, shell_state.cwd) if target else None
            warnings.append(f"Recursively changes ownership or permissions at {resolved or 'an unresolved target'}.")
        elif low_name == "dd":
            pass
        # Redirection to a block device is called out even when the command is unknown.
    for idx, (value, _, operator) in enumerate(tokens):
        if operator and value.lstrip("0123456789") in {">", ">>"} and idx + 1 < len(tokens):
            target = tokens[idx + 1][0]
            if target.startswith("/dev/") and target not in {"/dev/null", "/dev/zero"}:
                warnings.append(f"Redirection may overwrite block or device target {target}.")
    state = "unknown" if uncertainty else "available"
    summary = "; ".join(warnings) if warnings else "No known destructive effect was identified by the bounded parser."
    if state == "unknown":
        summary = "Shell effects are partly unresolved. " + summary
    return Explanation(state, summary, (), tuple(dict.fromkeys(warnings)), uncertainty)


_HIGH_IMPACT_MENTION = re.compile(
    r"(?<![A-Za-z0-9_./-])(?P<name>mkfs(?:\.[A-Za-z0-9_-]+)?|rm|dd|wipefs|fdisk|sfdisk|parted|sgdisk|mount|umount|sudo|chmod|chown)(?=$|[\s`])",
    re.IGNORECASE,
)
_MENTION_CONTEXT = re.compile(
    r"(?:\bwhat(?:\s+\w+){0,7}|\bhow(?:\s+\w+){0,7}|\b(?:risks?|effects?)\s+of|"
    r"\b(?:explain|describe)\s+(?:conceptually\s+)?(?:what(?:\s+\w+){0,4})?)\s*$",
    re.IGNORECASE,
)
_MENTION_ARGUMENT = re.compile(
    r"(?:--[A-Za-z][A-Za-z0-9-]*(?:=[A-Za-z0-9._/+:-]+)?|-[A-Za-z]+|"
    r"(?:if|of)=/[^\s,;?!`]+|/(?:[^\s,;?!`]*)?)"
)
_MENTION_LITERAL_ARGUMENT = re.compile(r"(?:'[A-Za-z0-9_./ -]{1,128}'|\"[A-Za-z0-9_./ -]{1,128}\"|[A-Za-z0-9_][A-Za-z0-9._-]{0,127})")


def _safe_mention_suffix(suffix: str) -> bool:
    """Require a natural-language boundary after an extracted quoted command."""
    if not suffix:
        return True
    # Whitespace can separate shell operators just as it separates prose. Do
    # not accept a quoted command prefix from a compound command such as
    # ``\"rm -rf /\" ; echo safe``. Dynamic execution is never needed here.
    remainder = suffix.lstrip()
    if remainder.startswith(("||", "&&")) or remainder[:1] in {"|", "&", ";", "<", ">"}:
        return False
    if suffix[0].isspace():
        return True
    if suffix[0] in ".,!?":
        remainder = suffix[1:].lstrip()
        if remainder.startswith(("||", "&&")) or remainder[:1] in {"|", "&", ";", "<", ">"}:
            return False
        return len(suffix) == 1 or suffix[1].isspace()
    return False


def _bounded_mentioned_command(query: str) -> str | None:
    """Extract only a high-impact command explicitly named in explanation prose.

    It captures only bounded literal commands in an explicit question or explanation
    context. Quoted command spans are token-checked but never evaluated or expanded.
    """
    if not isinstance(query, str) or not query or len(query) > 4096:
        return None
    for code in re.finditer(r"`([^`\r\n]{1,240})`", query):
        snippet = code.group(1).strip()
        if _is_bounded_command_candidate(snippet):
            return snippet
        match = _HIGH_IMPACT_MENTION.match(snippet)
        if not match:
            continue
        parsed = _mention_tokens(snippet, match, allow_plain=True)
        if parsed and " ".join(snippet.split()) == parsed:
            return parsed
    for index, quote in enumerate(query):
        if quote not in "'\"":
            continue
        prefix = query[:index]
        if not _MENTION_CONTEXT.search(prefix):
            continue
        end = index + 1
        escaped = False
        while end < len(query) and query[end] not in "\r\n":
            char = query[end]
            if char == quote and not escaped:
                break
            if char == "\\" and not escaped:
                escaped = True
            else:
                escaped = False
            end += 1
        if end >= len(query) or query[end] != quote:
            continue
        suffix = query[end + 1:]
        if not _safe_mention_suffix(suffix):
            continue
        snippet = query[index + 1:end].strip()
        try:
            bounded = bool(snippet) and len(snippet.encode("utf-8", errors="strict")) <= 240
        except UnicodeError:
            bounded = False
        if bounded and _is_bounded_command_candidate(snippet):
            return snippet
    for match in _HIGH_IMPACT_MENTION.finditer(query):
        if not _MENTION_CONTEXT.search(query[max(0, match.start() - 120):match.start()]):
            continue
        parsed = _mention_tokens(query, match)
        if parsed:
            return parsed
    return None


def _is_bounded_command_candidate(snippet: str) -> bool:
    """Accept only one literal high-impact command or a statically bounded shell -c form."""
    tokens, _ = _tokenize(snippet)
    if not tokens or any(operator for _, _, operator in tokens):
        return False
    command_sets = _command_words(tokens)
    if len(command_sets) != 1:
        return False
    words = _command_arguments(command_sets[0])
    if not words:
        return False
    name, args, reasons = _peel_execution_wrappers(words[0], words[1:])
    if reasons or not name:
        return False
    if _HIGH_IMPACT_MENTION.fullmatch(name):
        return True
    if name in _STATIC_SHELL_C_NAMES | _STATIC_SHELL_C_PATHS and len(args) == 2 and args[0] == "-c":
        nested_tokens, _ = _tokenize(args[1])
        for nested_command in _command_words(nested_tokens):
            nested_args = _command_arguments(nested_command)
            if not nested_args:
                continue
            nested_name, _, nested_reasons = _peel_execution_wrappers(nested_args[0], nested_args[1:])
            if not nested_reasons and _HIGH_IMPACT_MENTION.fullmatch(nested_name):
                return True
    return False


def _mention_tokens(text: str, match: re.Match[str], *, allow_plain: bool = False) -> str | None:
    tokens = [match.group("name")]
    position = match.end()
    if match.group("name").lower() == "sudo":
        # Preserve the narrow common privilege wrapper when it precedes a
        # recognized command; never reinterpret arbitrary following prose.
        for _ in range(3):
            whitespace = re.match(r"\s+", text[position:])
            if not whitespace:
                break
            start = position + whitespace.end()
            option = re.match(r"(?:--user=[A-Za-z0-9_-]+|-u\s+[A-Za-z0-9_-]+|-n|-i|--login|-E|--preserve-env)", text[start:])
            if not option:
                break
            tokens.append(option.group(0))
            position = start + option.end()
        whitespace = re.match(r"\s+", text[position:])
        if not whitespace:
            return None
        start = position + whitespace.end()
        nested = _HIGH_IMPACT_MENTION.match(text, start)
        if not nested or nested.group("name").lower() == "sudo":
            # A common dangerous form places the risky command inside a quoted
            # literal shell -c payload. Keep the complete wrapper so the effect
            # analyzer can inspect it; never unquote or execute that payload.
            nested_shell = re.match(
                r"(?P<shell>/bin/(?:sh|bash|dash)|/usr/bin/(?:sh|bash|dash)|sh|bash|dash)\s+-c\s+(?P<quote>['\"])",
                text[start:],
            )
            if nested_shell:
                shell_start = start
                quote = nested_shell.group("quote")
                end = shell_start + nested_shell.end()
                escaped = False
                while end < len(text) and text[end] not in "\r\n":
                    char = text[end]
                    if char == quote and not escaped:
                        break
                    if char == "\\" and not escaped:
                        escaped = True
                    else:
                        escaped = False
                    end += 1
                if end >= len(text) or text[end] != quote:
                    return None
                shell_command = text[shell_start:end + 1]
                try:
                    bounded = len(shell_command.encode("utf-8", errors="strict")) <= 240
                except UnicodeError:
                    bounded = False
                suffix = text[end + 1:]
                if not bounded or not _safe_mention_suffix(suffix):
                    return None
                command = " ".join((*tokens, shell_command))
                return command if _is_bounded_command_candidate(command) else None
            return None
        nested_command = _mention_tokens(text, nested, allow_plain=allow_plain)
        return " ".join((*tokens, nested_command)) if nested_command else None
    while position < len(text):
        whitespace = re.match(r"\s+", text[position:])
        if not whitespace:
            break
        start = position + whitespace.end()
        quoted_path = re.match(r"(?:(?P<assignment>if|of)=)?(?P<quote>['\"])(?P<path>/[^'\"\r\n,;?!`]*)(?P=quote)", text[start:])
        if quoted_path:
            prefix = f"{quoted_path.group('assignment')}=" if quoted_path.group('assignment') else ""
            argument = quoted_path
            argument_end = start + quoted_path.end()
            token = prefix + quoted_path.group("path")
        else:
            argument = _MENTION_ARGUMENT.match(text, start)
            argument_end = argument.end() if argument else position
            token = argument.group(0) if argument else ""
        if not argument and allow_plain:
            argument = _MENTION_LITERAL_ARGUMENT.match(text, start)
            argument_end = argument.end() if argument else position
            token = argument.group(0) if argument else ""
        if not argument:
            break
        if token.startswith("/") or token.startswith(("if=/", "of=/")) or allow_plain:
            token = token.rstrip(".,;:!?")
        if not token:
            break
        tokens.append(token)
        position = argument_end
    if re.match(r"\s*(?:\|\||&&|[|&;<>])", text[position:]):
        return None
    return " ".join(tokens)


class CommandKnowledge:
    """Explain and suggest using a passive inventory built from a system tree."""

    def __init__(self, inventory_dir: Path):
        self.inventory_dir = Path(inventory_dir)
        self._inventory_path = self.inventory_dir / "command-inventory.json"
        self._lock = threading.RLock()
        self._data: dict[str, object] = {}
        self.inventory_generation = ""
        self.inventory_coverage = {"commands": 0, "with_manual": 0, "without_manual": 0}
        self._loaded_fingerprint = _FINGERPRINT_UNSET
        self._load()

    @staticmethod
    def _fingerprint(info: os.stat_result) -> tuple[int, int, int, int, int, int, int]:
        return (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    def _path_fingerprint(self):
        try:
            info = self._inventory_path.lstat()
        except OSError:
            return None
        if not stat.S_ISREG(info.st_mode) or info.st_size > _INVENTORY_READ_LIMIT:
            return self._fingerprint(info)
        return self._fingerprint(info)

    def _read_inventory_snapshot(self) -> tuple[bytes, tuple[int, int, int, int, int, int, int]]:
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        before = self._inventory_path.lstat()
        before_fingerprint = self._fingerprint(before)
        if not stat.S_ISREG(before.st_mode) or before.st_size > _INVENTORY_READ_LIMIT:
            raise ValueError("Installed command inventory is not a bounded regular file")
        descriptor = os.open(self._inventory_path, flags)
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode) or self._fingerprint(opened) != before_fingerprint:
                raise ValueError("Installed command inventory changed before reading")
            chunks = []
            remaining = _INVENTORY_READ_LIMIT + 1
            while remaining:
                chunk = os.read(descriptor, min(64 * 1024, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b"".join(chunks)
            if len(raw) > _INVENTORY_READ_LIMIT:
                raise ValueError("Installed command inventory exceeded the read limit")
            after_open = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        after_path = self._fingerprint(self._inventory_path.lstat())
        if (
            self._fingerprint(after_open) != before_fingerprint
            or after_path != before_fingerprint
        ):
            raise ValueError("Installed command inventory changed while reading")
        return raw, before_fingerprint

    def _clear_loaded(self) -> None:
        self._data = {}
        self.inventory_generation = ""
        self.inventory_coverage = {"commands": 0, "with_manual": 0, "without_manual": 0}

    def _refresh_if_changed(self) -> None:
        current = self._path_fingerprint()
        if current != self._loaded_fingerprint:
            self._load()

    @_serialized
    def _load(self) -> None:
        self._clear_loaded()
        try:
            raw, fingerprint = self._read_inventory_snapshot()
            self._loaded_fingerprint = fingerprint
            data = json.loads(raw.decode("utf-8", errors="strict"))
            if not isinstance(data, dict) or data.get("schema") != _SCHEMA or not isinstance(data.get("commands"), dict):
                return
            generation = data.get("generation")
            if not isinstance(generation, str) or not re.fullmatch(r"[0-9a-f]{64}", generation):
                return
            unsigned = {key: value for key, value in data.items() if key != "generation"}
            if _sha256(_canonical_json(unsigned)) != generation:
                return
            self._data = data
            self.inventory_generation = generation
            commands = data["commands"]
            with_manual = sum(bool(item.get("documentation")) for item in commands.values() if isinstance(item, dict))
            self.inventory_coverage = {
                "commands": len(commands),
                "with_manual": with_manual,
                "without_manual": len(commands) - with_manual,
            }
        except (OSError, UnicodeError, json.JSONDecodeError, AttributeError, ValueError):
            self._loaded_fingerprint = self._path_fingerprint()
            self._clear_loaded()

    @property
    def stale_package_inventory(self) -> bool:
        with self._lock:
            self._refresh_if_changed()
            root_text = self._data.get("system_root")
            if not isinstance(root_text, str) or not self.inventory_generation:
                return False
            status = Path(root_text) / "var/lib/dpkg/status"
            try:
                current = _sha256(status.read_bytes()) if status.is_file() else ""
            except OSError:
                return True
            return current != self._data.get("status_digest")

    @_serialized
    def build_inventory(self, *, system_root: Path = Path("/")) -> str:
        """Build a passive inventory from dpkg metadata and files under system_root."""
        root = Path(system_root).resolve(strict=True)
        status_path = root / "var/lib/dpkg/status"
        packages = _status_packages(status_path)
        package_files: dict[str, set[str]] = {}
        owner_by_path: dict[str, list[str]] = {}
        info = root / "var/lib/dpkg/info"
        if info.is_dir():
            for listed in sorted(info.glob("*.list")):
                package_key = listed.name[:-5]
                package = package_key
                if package not in packages and ":" in package_key:
                    base, architecture = package_key.rsplit(":", 1)
                    package_info = packages.get(base)
                    if package_info and package_info.get("architecture") == architecture:
                        package = base
                if package not in packages:
                    continue
                paths = set(_read_list_file(listed))
                package_files[package] = paths
                for item in paths:
                    owner_by_path.setdefault(item, []).append(package)
        commands: dict[str, dict[str, object]] = {}
        bindir = root / "usr/bin"
        if bindir.is_dir():
            for executable in sorted(bindir.iterdir(), key=lambda item: item.name):
                if not _NAME_RE.fullmatch(executable.name) or not executable.is_file():
                    continue
                virtual_path = "/usr/bin/" + executable.name
                owners = owner_by_path.get(virtual_path, [])
                if not owners or not _inside(executable, root):
                    continue
                try:
                    target = executable.resolve(strict=True)
                    mode = target.stat().st_mode
                    if os.name != "nt" and not (mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)):
                        continue
                    if not _inside(target, root) or not target.is_file():
                        continue
                    target_virtual = "/" + target.relative_to(root).as_posix()
                    if target_virtual not in owner_by_path:
                        continue
                    binary_digest = _sha256(target.read_bytes())
                except OSError:
                    continue
                package = sorted(owners)[0]
                docs: list[dict[str, str]] = []
                for doc_path in sorted(package_files.get(package, ())):
                    if not _MAN_RE.fullmatch(doc_path) or PurePosixPath(doc_path).name.split(".", 1)[0] != executable.name:
                        continue
                    source = root.joinpath(*PurePosixPath(doc_path.lstrip("/")).parts)
                    try:
                        if not _inside(source, root) or not source.is_file():
                            continue
                        doc_target = source.resolve(strict=True)
                        doc_target_virtual = "/" + doc_target.relative_to(root).as_posix()
                        if doc_target_virtual not in owner_by_path:
                            continue
                        raw = source.read_bytes()
                        docs.append({
                            "source_kind": "installed-manpage",
                            "path": doc_path,
                            "target": doc_target_virtual,
                            "package": package,
                            "version": packages[package]["version"],
                            "digest": _sha256(raw),
                        })
                    except OSError:
                        continue
                commands[executable.name] = {
                    "executable": virtual_path,
                    "target": "/" + target.relative_to(root).as_posix(),
                    "package": package,
                    "version": packages[package]["version"],
                    "architecture": packages[package]["architecture"],
                    "digest": binary_digest,
                    "documentation": docs,
                }
        status_digest = _sha256(status_path.read_bytes()) if status_path.is_file() else ""
        payload: dict[str, object] = {
            "schema": _SCHEMA,
            "system_root": str(root),
            "status_digest": status_digest,
            "commands": commands,
        }
        generation = _sha256(_canonical_json(payload))
        payload["generation"] = generation
        self.inventory_dir.mkdir(parents=True, exist_ok=True)
        temp_path = self._inventory_path.with_name(self._inventory_path.name + ".tmp")
        with temp_path.open("wb") as handle:
            handle.write(_canonical_json(payload))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, self._inventory_path)
        self._load()
        return generation

    @staticmethod
    def classify_effects(line: str, shell_state: ShellState) -> Explanation:
        return _effect_explanation(line, shell_state)

    def _current_doc(self, doc: dict[str, str]) -> bool:
        root_text = self._data.get("system_root")
        if not isinstance(root_text, str):
            return False
        root = Path(root_text)
        path = root.joinpath(*PurePosixPath(doc["path"].lstrip("/")).parts)
        try:
            target = path.resolve(strict=True)
            return (
                _inside(path, root)
                and _inside(target, root)
                and path.is_file()
                and "/" + target.relative_to(root).as_posix() == doc.get("target")
                and _sha256(path.read_bytes()) == doc.get("digest")
            )
        except OSError:
            return False

    def _current_executable(self, record: dict[str, object]) -> bool:
        root_text = self._data.get("system_root")
        virtual_path = record.get("executable")
        if not isinstance(root_text, str) or not isinstance(virtual_path, str):
            return False
        root = Path(root_text)
        path = root.joinpath(*PurePosixPath(virtual_path.lstrip("/")).parts)
        try:
            target = path.resolve(strict=True)
            return (
                _inside(path, root)
                and _inside(target, root)
                and target.is_file()
                and "/" + target.relative_to(root).as_posix() == record.get("target")
                and _sha256(target.read_bytes()) == record.get("digest")
            )
        except (OSError, ValueError, RuntimeError):
            return False

    def _parsed(self, query: str, shell_state: ShellState) -> tuple[str, list[str], tuple[str, ...]]:
        tokens, uncertainty = _tokenize(query)
        if any(op for _, _, op in tokens):
            uncertainty = tuple(dict.fromkeys(uncertainty + ("multiple shell constructs are not fully explained",)))
        words = [value for value, _, op in tokens if not op]
        if not words:
            return "", [], uncertainty
        name, args = words[0], words[1:]
        if name in shell_state.functions:
            return name, args, tuple(dict.fromkeys(uncertainty + (f"function {name!r} is not analyzed",)))
        seen: set[str] = set()
        while name in shell_state.aliases:
            if name in seen:
                return name, args, tuple(dict.fromkeys(uncertainty + ("alias cycle is not expanded",)))
            seen.add(name)
            alias_tokens, alias_uncertainty = _tokenize(shell_state.aliases[name])
            if alias_uncertainty or any(op for _, _, op in alias_tokens):
                return name, args, tuple(dict.fromkeys(uncertainty + ("alias contains unsupported shell syntax",)))
            alias_words = [value for value, _, _ in alias_tokens]
            if not alias_words:
                return name, args, tuple(dict.fromkeys(uncertainty + ("empty alias is not expanded",)))
            name, args = alias_words[0], alias_words[1:] + args
        name, args, wrapper_uncertainty = _peel_execution_wrappers(name, args)
        return name, args, tuple(dict.fromkeys(uncertainty + wrapper_uncertainty))

    @_refresh_locked
    def explain(self, query: str, shell_state: ShellState) -> Explanation:
        effects = self.classify_effects(query, shell_state)

        def unverified(state: str, text: str, reasons: tuple[str, ...]) -> Explanation:
            return Explanation(state, text, (), effects.warnings, tuple(dict.fromkeys(effects.uncertainty + reasons)))

        if not self.inventory_generation:
            return unverified("unavailable", "Installed command inventory is unavailable.", ("inventory has not been built",))
        if self.stale_package_inventory:
            return unverified("unknown", "Installed package metadata changed after the command inventory was built.", ("stale package inventory; rebuild is required",))
        name, args, uncertainty = self._parsed(query, shell_state)
        if uncertainty:
            return unverified("unknown", "The command contains shell syntax that cannot be resolved safely.", uncertainty)
        record_name = name
        if "/" in name:
            basename = name.rsplit("/", 1)[-1]
            if name != "/usr/bin/" + basename:
                return unverified("unavailable", f"{name} is not in the installed executable inventory.", ("executable path is outside the trusted inventory",))
            record_name = basename
        record = self._data.get("commands", {}).get(record_name) if isinstance(self._data.get("commands"), dict) else None
        if not isinstance(record, dict):
            return unverified("unavailable", f"{name or 'Command'} is not in the installed executable inventory.", ("program is not present in the trusted installed inventory",))
        if not self._current_executable(record):
            return unverified("unknown", f"The installed executable for {name} changed after inventory; its identity is unverified.", ("stale executable identity",))
        docs = tuple(doc for doc in record.get("documentation", []) if isinstance(doc, dict))
        if any(not self._current_doc(doc) for doc in docs):
            return unverified("unknown", f"Documentation for {name} changed after inventory; its claims are unverified.", ("installed documentation is stale",))
        try:
            manual_bytes = [_manual_bytes(Path(self._data['system_root']).joinpath(*PurePosixPath(doc['path'].lstrip('/')).parts), doc['digest']) for doc in docs]
            options = set().union(*(_manual_options(raw) for raw in manual_bytes)) if docs else set()
        except (OSError, ValueError, EOFError, lzma.LZMAError, gzip.BadGzipFile):
            return unverified("unknown", f"Installed documentation for {name} is unreadable; option claims are unavailable.", ("installed documentation could not be decoded",))
        verified_options, unknown_options = _resolved_options(args, options)
        if unknown_options:
            return Explanation("unknown", f"{name} is installed, but the option {unknown_options[0]} is not verified in its installed manual.", docs, effects.warnings, tuple(dict.fromkeys(effects.uncertainty + ("option is not documented by the verified installed manual",))))
        text = f"{name} is installed from {record['package']} version {record['version']}."
        if docs:
            meanings = [_manual_summary(raw, verified_options) for raw in manual_bytes[:2]]
            meaning = '\n'.join(x for x in meanings if x)
            text += '\nInstalled manual:\n' + meaning if meaning else '\nThe installed manual has no supported summary section.'
        else:
            text += " No trusted installed manual was found, so option details are unavailable."
        return Explanation("available", text, docs, effects.warnings, effects.uncertainty)

    def mentioned_command(self, query: str) -> str | None:
        """Return a bounded high-impact command phrase explicitly named in prose."""
        return _bounded_mentioned_command(query)

    @_refresh_locked
    def explain_mention(self, query: str, shell_state: ShellState) -> Explanation | None:
        """Explain a recognized command mention from current local sources only.

        A detected mention never goes through the model fallback. Missing or stale
        manual data remains an explicit degraded result, while independently
        recognized effects (such as an unresolved disk target) remain visible.
        """
        command = self.mentioned_command(query)
        if command is None:
            return None
        details = self.explain(command, shell_state)
        effective_name, _, _ = self._parsed(command, shell_state)
        name = effective_name.rsplit("/", 1)[-1].lower()
        warnings = tuple(dict.fromkeys(details.warnings))
        uncertainty = tuple(dict.fromkeys(details.uncertainty))
        state = details.state
        text = details.text

        if state == "available" and not details.sources:
            state = "unknown"
            uncertainty = tuple(dict.fromkeys((*uncertainty, "trusted installed manual is unavailable")))
        if state == "available" and uncertainty:
            state = "unknown"

        if name == "rm" and state == "available":
            recursive = bool(re.search(r"(?:^|\s)(?:--recursive|-(?!-)[A-Za-z]*[rR][A-Za-z]*)(?:\s|$)", command))
            if recursive:
                fact = (
                    "This form requests recursive deletion. GNU rm normally protects the OS root from "
                    "recursive deletion; --no-preserve-root disables that protection."
                )
            else:
                fact = (
                    "This form is non-recursive: rm needs -r, -R, or --recursive to remove directory trees. "
                    "The -f option controls prompting and missing operands. Root is not universally required "
                    "to unlink a file; permissions depend on the target path and filesystem restrictions."
                )
            text += "\n\nSafety context: " + fact
        elif warnings:
            text += "\n\nEffect analysis: " + "; ".join(warnings)

        if warnings:
            text += "\n\nWarning: " + "\n".join(warnings)
        if uncertainty:
            text += "\n\nUncertainty: " + "; ".join(uncertainty)
        return Explanation(state, text, details.sources, warnings, uncertainty)

    @_refresh_locked
    def suggest(self, line: str, cursor: int, shell_state: ShellState) -> list[Suggestion]:
        if not isinstance(cursor, int) or isinstance(cursor, bool) or cursor < 0 or cursor > len(line):
            return []
        if not self.inventory_generation:
            return []
        if self.stale_package_inventory:
            return []
        prefix = line[:cursor]
        name, args, uncertainty = self._parsed(prefix, shell_state)
        record_name = name
        if "/" in name:
            basename = name.rsplit("/", 1)[-1]
            if name != "/usr/bin/" + basename:
                return []
            record_name = basename
        commands = self._data.get("commands", {})
        record = commands.get(record_name) if isinstance(commands, dict) else None
        if record is None and cursor == len(line) and re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', prefix):
            matches = sorted(candidate for candidate in commands if candidate.startswith(prefix))[:8]
            return [suggestion for candidate in matches for suggestion in self.suggest(candidate,len(candidate),shell_state)]
        if not isinstance(record, dict):
            return []
        if not self._current_executable(record):
            return []
        docs = tuple(doc for doc in record.get("documentation", []) if isinstance(doc, dict))
        if any(not self._current_doc(doc) for doc in docs):
            return []
        effect = self.classify_effects(prefix, shell_state)
        suggestion_uncertainty = list(uncertainty + effect.uncertainty)
        try:
            documented_options = set().union(*(
                _manual_options(_manual_bytes(Path(self._data["system_root"]).joinpath(*PurePosixPath(doc["path"].lstrip("/")).parts), doc['digest']))
                for doc in docs
            )) if docs else set()
        except (OSError, ValueError, EOFError, lzma.LZMAError, gzip.BadGzipFile):
            return []
        if cursor == len(line) and ' ' in prefix:
            fragment = prefix.rsplit(' ',1)[-1]
            if fragment.startswith('-') and fragment not in documented_options:
                matches = sorted(option for option in documented_options if option.startswith(fragment))[:8]
                if matches:
                    initial = prefix[:-len(fragment)]
                    return [suggestion for option in matches for suggestion in self.suggest(initial+option,len(initial+option),shell_state)]
        if not docs:
            suggestion_uncertainty.append('installed documentation is unavailable')
        _, unknown_options = _resolved_options(args, documented_options)
        if unknown_options:
            suggestion_uncertainty.append("option is not verified by the installed manual")
        risky = bool(effect.warnings)
        risk = "unknown" if suggestion_uncertainty or effect.state == "unknown" else "destructive" if risky else "ordinary"
        return [Suggestion(
            suggestion_id=_sha256((self.inventory_generation + "\0" + prefix).encode())[:24],
            text=line if cursor != len(line) else prefix,
            executable=name,
            arguments=tuple(args),
            installed_version=str(record["version"]),
            documentation=docs,
            effects=effect.warnings,
            privilege="elevated" if re.search(r"(?:^|\s)(?:sudo|doas|pkexec)(?:\s|$)", prefix) else "user",
            risk=risk,
            uncertainty=tuple(dict.fromkeys(suggestion_uncertainty)),
        )]
