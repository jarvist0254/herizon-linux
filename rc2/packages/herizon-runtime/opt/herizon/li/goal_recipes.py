"""Select offline, read-only Linux scripts. Never interpolate goal text."""
import re


def recipe(goal: str):
    if not isinstance(goal, str) or not goal.strip() or len(goal) > 8192:
        return None
    text = " ".join(goal.casefold().split())

    def has(pattern):
        return bool(re.search(r"\b(?:" + pattern + r")\b", text))

    if not has(r"script|program|utility|tool|write|create|generate|build|make|code|develop|implement"):
        return None
    if has(r"delete|deleting|destroy|deduplicate|remove|removing|rename|move|overwrite|sudo|upload|email|send|encrypt|sync|install|repair|clean up|purge|follow symlinks|powershell|nodejs|javascript|ruby|perl|rust"):
        return None
    python = has(r"python(?:3)?|py")
    shell = has(r"bash|shell|sh")
    duplicates = has(r"dupes?|duplicates?|duplicated files?|identical files?|same content")
    inventory = (duplicates or has(r"inventor(?:y|ies)|file manifest|file catalog(?:ue)?|index files")) and has(
        r"files?|folders?|directories|directory|tree|filesystem|disk|paths?")
    health = has(r"health|diagnostics?|system status|system report|system information|system stats") and has(
        r"system|machine|linux|computer|host|desktop|disk|memory|uptime")
    summary = has("csv") and has("markdown|md") and has(
        r"analy[sz](?:e|ing)|analysis|summar(?:y|ies|i[sz]e|i[sz]ing)|report|profile")
    if sum((inventory, health, summary)) != 1 or (python and shell):
        return None
    if summary and not shell:
        return "csv_summary.py", _SUMMARY
    as_json = has("json") and not has(r"no json|without json|not json")
    if inventory and not shell:
        digest = (duplicates or has(r"sha[ -]?256|checksums?|hash(?:es|ing)?")) and not has(
            r"(?:without|no|skip|disable|avoid) (?:any )?(?:duplicates?|dupes?|hash(?:es|ing)?|checksums?|sha[ -]?256)")
        return "file_inventory.py", (_INVENTORY.replace("@FORMAT@", "json" if as_json else "csv")
                                      .replace("@DIGEST@", "True" if digest else "False"))
    if health and not python and not has("csv"):
        return "system_health.sh", _HEALTH.replace("@MODE@", "json" if as_json else "text")
    return None


_INVENTORY = r'''#!/usr/bin/env python3
"""Inventory regular files under ROOT on Linux with optional duplicate detection.

Write CSV or a JSON array to stdout. Use -o for a NEW report outside ROOT.
Symlinks, devices, FIFOs and sockets are skipped. No input files are changed.
Duplicates refer to the first matching path in deterministic traversal order.
Hard-linked names count as separate entries. CSV prefixes potential spreadsheet
formulas with a single quote. Choose JSON to preserve exact filenames.
Exit 0 for a complete scan, 1 for partial results, 2 for usage or I/O errors.
"""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from contextlib import nullcontext


COLUMNS = ("path", "size_bytes", "mtime_ns", "sha256", "duplicate_of")
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def options():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", type=Path, help="Directory to inspect recursively")
    parser.add_argument("-o", "--output", type=Path,
                        help="New report file outside the tree (default stdout)")
    parser.add_argument("--format", choices=("csv", "json"), default="@FORMAT@",
                        help="Output format (default %(default)s)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--duplicates", "--sha256", action="store_true", dest="digest",
                      help="Stream SHA-256 for each file and mark later matches")
    mode.add_argument("--no-duplicates", "--no-hash", action="store_false", dest="digest",
                      help="Read metadata only")
    parser.set_defaults(digest=@DIGEST@)
    return parser.parse_args()


def signature(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def hash_file(parent, name, expected):
    # Refuse a link or FIFO substituted between stat and open.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
    fd = os.open(name, flags, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or signature(info) != signature(expected):
            raise OSError("file changed before hashing")
        digest = hashlib.sha256()
        while True:
            block = os.read(fd, 1024 * 1024)
            if not block:
                break
            digest.update(block)
        final = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if signature(final) != signature(expected) or signature(os.fstat(fd)) != signature(expected):
            raise OSError("file changed during hashing")
        return digest.hexdigest()
    finally:
        os.close(fd)


def directory(root_fd, parts):
    # Reopen from the pinned root so queued entries cannot redirect through
    # a symlink. Keep only a bounded number of directory descriptors open.
    current = os.dup(root_fd)
    try:
        for name in parts:
            child = os.open(name, DIRECTORY, dir_fd=current)
            os.close(current)
            current = child
        return current
    except BaseException:
        os.close(current)
        raise


class Scan:
    def __init__(self, digest):
        self.digest = digest
        self.first = {}
        self.errors = self.count = self.matches = 0

    def warn(self, parts, exc):
        self.errors += 1
        print("Skipped", ascii("/".join(parts) or "."), ascii(str(exc)), file=sys.stderr)

    def rows(self, root_fd):
        stack = [()]
        visited = set()
        while stack:
            parts = stack.pop()
            try:
                fd = directory(root_fd, parts)
            except OSError as exc:
                self.warn(parts, exc)
                continue
            try:
                info = os.fstat(fd)
                key = (info.st_dev, info.st_ino)
                if key in visited:
                    self.warn(parts, OSError("repeated directory"))
                    continue
                visited.add(key)
                try:
                    names = sorted(os.listdir(fd))
                except OSError as exc:
                    self.warn(parts, exc)
                    continue
                children = []
                for name in names:
                    path = parts + (name,)
                    try:
                        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        if stat.S_ISDIR(info.st_mode):
                            children.append(path)
                            continue
                        if not stat.S_ISREG(info.st_mode):
                            continue
                        digest = hash_file(fd, name, info) if self.digest else ""
                    except OSError as exc:
                        self.warn(path, exc)
                        continue
                    label = "/".join(path)
                    first = self.first.get(digest, "") if digest else ""
                    if digest and not first:
                        self.first[digest] = label
                    self.count += 1
                    self.matches += bool(first)
                    yield dict(path=label, size_bytes=info.st_size, mtime_ns=info.st_mtime_ns,
                               sha256=digest, duplicate_of=first)
                stack.extend(reversed(children))
            finally:
                os.close(fd)


def csv_path(value):
    if value and (value[0] in "\t\r\n" or value.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + value
    return value


def write_report(stream, rows, fmt):
    if fmt == "csv":
        writer = csv.DictWriter(stream, fieldnames=COLUMNS, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        for row in rows:
            for key in ("path", "duplicate_of"):
                row[key] = csv_path(row[key])
            writer.writerow(row)
    else:
        stream.write("[")
        for index, row in enumerate(rows):
            if index:
                stream.write(",")
            stream.write("\n")
            json.dump(row, stream, ensure_ascii=True)
        stream.write("\n]\n")


def main():
    args = options()
    try:
        if args.root.is_symlink():
            raise ValueError("ROOT must not be a symbolic link")
        root = args.root.resolve(strict=True)
        fd = os.open(root, DIRECTORY)
        try:
            if args.output:
                target = args.output.parent.resolve(strict=True) / args.output.name
                if root == target or root in target.parents:
                    raise ValueError("choose a report path outside ROOT")
                destination = target.open("x", encoding="utf-8", errors="backslashreplace", newline="")
            else:
                sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace", newline="")
                destination = nullcontext(sys.stdout)
            scan = Scan(args.digest)
            with destination as stream:
                write_report(stream, scan.rows(fd), args.format)
                stream.flush()
        finally:
            os.close(fd)
    except (OSError, RuntimeError, ValueError) as exc:
        print("Inventory error:", ascii(str(exc)), file=sys.stderr)
        return 2
    print(f"{scan.count} files, {scan.matches} later matches, {scan.errors} errors", file=sys.stderr)
    return 1 if scan.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


_SUMMARY = r'''#!/usr/bin/env python3
"""Summarize a UTF-8 CSV with a header as a Markdown table.

The first logical record supplies the column names. Each following record
must have the same width. Blank fields and whitespace count as missing.
Minimum and maximum refer to finite decimal values, even in mixed columns.
No data samples are copied to the report. Only header labels are displayed.

Write to stdout or pass --output for a new file. No files are overwritten.
Exit 0 on success, 1 on input or output errors, 2 on invalid CLI arguments.
"""
import argparse
import csv
from decimal import Decimal, InvalidOperation
import os
from pathlib import Path
import re
import stat
import sys
import unicodedata


MAX_COLUMNS = 512
MAX_RECORD = 262144
MAX_FIELD = 65536
MAX_LABEL = 128
MAX_NUMBER = 128
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,5})?")


class RecordLines:
    """Bound each logical record, including all quoted physical lines."""

    def __init__(self, stream):
        self.stream = stream
        self.remaining = MAX_RECORD

    def __iter__(self):
        return self

    def __next__(self):
        line = self.stream.readline(self.remaining + 1)
        if not line:
            raise StopIteration
        self.remaining -= len(line)
        if self.remaining < 0:
            raise ValueError(f"logical record exceeds {MAX_RECORD} characters")
        return line


def records(stream, delimiter):
    csv.field_size_limit(MAX_FIELD)
    lines = RecordLines(stream)
    reader = csv.reader(lines, delimiter=delimiter, strict=True)
    while True:
        lines.remaining = MAX_RECORD
        try:
            row = next(reader)
        except StopIteration:
            return
        except (csv.Error, ValueError) as exc:
            raise ValueError(f"invalid CSV near line {reader.line_num + 1}: {exc}") from exc
        if len(row) > MAX_COLUMNS:
            raise ValueError(f"line {reader.line_num}: more than {MAX_COLUMNS} columns")
        yield reader.line_num, row


def markdown_label(text):
    # Encode punctuation as numeric entities so a label cannot close a table
    # cell, create a link or inject markup. Hide invisible directional controls.
    text = " ".join(text.split())
    text = "".join(c for c in text if not unicodedata.category(c).startswith("C"))
    if not text:
        return "(unnamed)"
    if len(text) > MAX_LABEL:
        text = text[:MAX_LABEL] + "…"
    return "".join(c if c.isalnum() or c == " " else f"&#{ord(c)};" for c in text)


def number(text):
    # Avoid evaluating expressions, accepting special float values or
    # converting large integers through a lossy binary floating-point value.
    if len(text) > MAX_NUMBER or not NUMBER.fullmatch(text):
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


class Column:
    def __init__(self, name):
        self.label = markdown_label(name)
        self.missing = 0
        self.numeric = 0
        self.other = 0
        self.low = None
        self.high = None

    def observe(self, cell):
        text = cell.strip()
        if not text:
            self.missing += 1
            return
        value = number(text)
        if value is None:
            self.other += 1
            return
        self.numeric += 1
        if self.low is None or value < self.low:
            self.low = value
        if self.high is None or value > self.high:
            self.high = value

    def render(self, position):
        low = str(self.low) if self.low is not None else "—"
        high = str(self.high) if self.high is not None else "—"
        return (f"| {position} | {self.label} | {self.missing} | {self.numeric} | "
                f"{self.other} | {low} | {high} |")


def summarize(stream, delimiter):
    iterator = records(stream, delimiter)
    first = next(iterator, None)
    if not first or not first[1]:
        raise ValueError("expected a nonempty CSV header")
    columns = [Column(name) for name in first[1]]
    count = 0
    for line, row in iterator:
        if len(row) != len(columns):
            raise ValueError(f"line {line}: expected {len(columns)} columns, found {len(row)}")
        for col, cell in zip(columns, row):
            col.observe(cell)
        count += 1
    return count, columns


def report(count, columns):
    yield "# CSV summary"
    yield ""
    yield f"Data rows: {count}"
    yield f"Columns: {len(columns)}"
    yield f"Missing cells: {sum(col.missing for col in columns)}"
    yield ""
    yield "| Position | Column | Missing | Numeric | Other | Minimum | Maximum |"
    yield "| ---: | :--- | ---: | ---: | ---: | ---: | ---: |"
    for index, col in enumerate(columns, 1):
        yield col.render(index)
    yield ""
    yield "Missing means empty or whitespace only. Column positions start at 1."
    yield "Ranges include numeric cells only. An em dash means no numeric cells."
    yield "Other includes nonfinite values and numbers longer than 128 characters"
    yield "or with more than five exponent digits. Labels are limited to 128 characters."


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input", type=Path, help="Regular CSV file with header")
    parser.add_argument("-o", "--output", type=Path, help="New Markdown file (default stdout)")
    parser.add_argument("--delimiter", choices=("comma", "semicolon", "tab"), default="comma")
    args = parser.parse_args()
    delimiter = {"comma": ",", "semicolon": ";", "tab": "\t"}[args.delimiter]
    try:
        if not stat.S_ISREG(args.input.lstat().st_mode):
            raise ValueError("input must be a regular file, not a link or device")
        # O_NONBLOCK avoids waiting on a FIFO substituted after the initial check.
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
        fd = os.open(args.input, flags)
        with os.fdopen(fd, "r", encoding="utf-8-sig", newline="") as stream:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("input is not a regular file")
            count, columns = summarize(stream, delimiter)
            after = os.fstat(fd)
            if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                raise ValueError("input changed during scan")
        # Create the destination only after validating the entire input.
        content = "\n".join(report(count, columns)) + "\n"
        if args.output:
            with args.output.open("x", encoding="utf-8", newline="\n") as output:
                output.write(content)
        else:
            sys.stdout.reconfigure(encoding="utf-8", newline="\n")
            sys.stdout.write(content)
            sys.stdout.flush()
    except (OSError, ValueError) as exc:
        print("CSV summary error:", ascii(str(exc)), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


_HEALTH = r'''#!/usr/bin/env bash
# Read-only Linux health snapshot. Standard output is the report.
# Exit 1 for missing information, 2 for usage or output errors.
set -u
export LC_ALL=C
mode=@MODE@
while (($#)); do
    case "$1" in
        --json) mode=json ;;
        --text) mode=text ;;
        -h|--help) printf '%s\n' 'Usage: system_health.sh [--text|--json]'; exit 0 ;;
        *) printf 'Unknown option: %q\n' "$1" >&2; exit 2 ;;
    esac
    shift
done

status=0
capture() {
    local key="$1" value
    shift
    if ! value=$("$@" 2>/dev/null) || [[ -z $value ]]; then
        printf 'Unavailable: %s\n' "$key" >&2
        value=unavailable
        status=1
    fi
    printf -v "$key" '%s' "$value"
}

# Read os-release as data without sourcing it.
capture os awk -F= '/^PRETTY_NAME=/{sub(/^PRETTY_NAME=/,"");gsub(/^"|"$/,"");print;exit}' /etc/os-release
capture timestamp date -u '+%Y-%m-%dT%H:%M:%SZ'
capture kernel uname -r
capture architecture uname -m
capture uptime uptime -p
capture memory free -h
capture disk df -hP -- /

if [[ $mode == json ]]; then
    if ! command -v python3 >/dev/null 2>&1; then
        printf '%s\n' 'JSON output requires Python 3. Try --text.' >&2
        exit 2
    fi
    python3 -I -S -c '
import json, sys
fields = ("timestamp_utc", "os", "kernel", "architecture", "bash", "uptime", "memory", "disk")
data = dict(zip(fields, sys.argv[1:9]))
data["complete"] = sys.argv[9] == "0"
print(json.dumps(data, indent=2))
' "$timestamp" "$os" "$kernel" "$architecture" "$BASH_VERSION" "$uptime" "$memory" "$disk" "$status" || exit 2
else
    printf 'System health at %s\nOS: %s\nKernel: %s\nArchitecture: %s\nBash: %s\nUptime: %s\n\nMemory\n%s\n\nRoot filesystem\n%s\n' \
        "$timestamp" "$os" "$kernel" "$architecture" "$BASH_VERSION" "$uptime" "$memory" "$disk" || exit 2
fi
exit "$status"
'''

