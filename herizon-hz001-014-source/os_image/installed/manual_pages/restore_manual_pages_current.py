#!/usr/bin/env python3
"""Restore only verified, currently-installed Debian manual payloads.

This is a root-invoked, no-apt/no-dpkg-state helper. Its only persistent
changes are the exact /usr/share/man payloads in the pinned input set and the
single reviewed dpkg path-exclude line. Mounting, image identity and resource
admission remain the caller's responsibility and are independently bound by a
required root-binding receipt.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import signal
import stat
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path
from typing import Any


OWNER_AUDIT_SHA256 = "c5327d35d3a7a1ace1f46d86277324c437b9e00365014fbc8fa61c843af6e7a3"
DOWNLOAD_RECEIPT_SHA256 = "edfa516ab3b328263746958420583e197ba7d248cddf858cfa6af1510856828c"
PAYLOAD_REPORT_SHA256 = "b6aba2a790713d73c1ae64a04f5cf99bf7a88fcbb019abb236bc3b328e261a4e"
COVERAGE_REPORT_SHA256 = "3b7f69ec67acbc4b7ab9603b92cbfacd73007c934135fac9730731ee237e042c"
STATUS_SHA256 = "c48991831140b3d1dfc22eddc7757e8bd9a6c558824e8098d31f119c48f4df51"
DOCKER_CONFIG_SHA256 = "050ba34b74480e1cc00dd774153e729e76553b0af595e0d517fddc95b855d4ce"
APT_SOURCES_SHA256 = "cf4ee985477eee2bd99f00ba423ce72469d18626c0fffc44fd03252653f81838"
KEYRING_TARGET_SHA256 = "506b815cbb32d9b6066b4a2aa524071e071761e7e7f68c3ac74f3061ba852017"
POLICY_RC_SHA256 = "c2bcd9decf63ff2c0d9f473f38bc3607900530aad80f99139855d56678456230"
MANUAL_FILTER = b"path-exclude /usr/share/man/*\n"
EXPECTED_ROOT = "/root/herizon-100-sprint-20261009/build-volume-90456/final-builder-root-20261009T90456Z"
EXPECTED_MOUNT_TARGET = "/root/herizon-100-sprint-20261009/build-volume-90456"
EXPECTED_ROOT_UUID = "bcdf3400-3074-4465-ba16-3b69fa792ae2"
EXPECTED_IMAGE_PATH = "/mnt/d/HerizonBuildVolume-20261009/build-volume-90456.sparse.ext4"
EXPECTED_IMAGE_BYTES = 206_158_430_208
EXPECTED_ARCHIVE_DIR = "/mnt/d/HerizonBuildVolume-20261009/manual-page-restoration-archives-003/archives"
EXPECTED_ARCHIVE_BYTES = 172_293_632
EXPECTED_ARCHIVE_COUNT = 189
EXPECTED_PAYLOAD_ROWS = 3654
MAX_JSON_BYTES = 64 * 1024 * 1024
# The largest reviewed signed DEB exceeds 64 MiB, so archive reads need their own bound.
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_TOTAL_MANUAL_BYTES = 256 * 1024 * 1024
MAX_TREE_ENTRIES = 30_000
MAX_TREE_BYTES = 512 * 1024 * 1024
MAX_TAR_MEMBERS_PER_PACKAGE = 100_000
PACKAGE_SCAN_TIMEOUT_SECONDS = 180


class Refusal(RuntimeError):
    """A fail-closed precondition or verification refusal."""


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path, cap: int = MAX_JSON_BYTES) -> tuple[str, int]:
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode) or st.st_size > cap:
        raise Refusal(f"input is not a bounded regular file: {path}")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    h = hashlib.sha256()
    count = 0
    try:
        now = os.fstat(fd)
        if (now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns, now.st_ctime_ns) != (
            st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
        ):
            raise Refusal(f"input changed before read: {path}")
        while True:
            block = os.read(fd, 1024 * 1024)
            if not block:
                break
            count += len(block)
            if count > cap:
                raise Refusal(f"input exceeded bound: {path}")
            h.update(block)
        after = os.fstat(fd)
        if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
            st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
        ) or count != st.st_size:
            raise Refusal(f"input changed while read: {path}")
    finally:
        os.close(fd)
    return h.hexdigest(), count


def _read_pinned_json(path: Path, expected_sha256: str) -> dict[str, Any]:
    digest, size = _sha_file(path)
    if digest != expected_sha256:
        raise Refusal(f"pinned JSON SHA-256 mismatch: {path}")
    data = path.read_bytes()
    if len(data) != size or _sha_bytes(data) != expected_sha256:
        raise Refusal(f"pinned JSON changed after hash: {path}")

    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise Refusal(f"duplicate JSON key: {key}")
            out[key] = value
        return out

    try:
        obj = json.loads(data, object_pairs_hook=pairs)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Refusal(f"invalid pinned JSON: {path}: {exc}") from exc
    if not isinstance(obj, dict):
        raise Refusal(f"pinned JSON is not an object: {path}")
    return obj


def normalize_tar_path(raw: str) -> str:
    if not isinstance(raw, str) or not raw or "\x00" in raw or "\\" in raw:
        raise Refusal("invalid archive path")
    while raw.startswith("./"):
        raw = raw[2:]
    raw = raw.rstrip("/")
    if raw in ("", "."):
        return ""
    if raw.startswith("/"):
        raise Refusal("absolute archive path")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise Refusal("non-canonical or traversal archive path")
    # Non-manual payload is never extracted, but traversal was already refused.
    return "/".join(parts)


def validate_link_target(member_path: str, target: str) -> str:
    if not isinstance(target, str) or not target or "\x00" in target or "\\" in target:
        raise Refusal("invalid symlink target")
    if target.startswith("/"):
        raise Refusal("absolute manual symlink target")
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(member_path), target))
    if resolved in (".", "..") or resolved.startswith("../") or not resolved.startswith("usr/share/man/"):
        raise Refusal("manual symlink escapes /usr/share/man")
    return resolved


def _entry_signature(row: dict[str, Any]) -> tuple[Any, ...]:
    kind = row.get("type")
    if kind not in {"directory", "regular", "symlink"}:
        raise Refusal(f"unsupported manual payload type: {kind}")
    required = ("mode", "uid", "gid", "size")
    if any(type(row.get(k)) is not int for k in required):
        raise Refusal("manual payload metadata has invalid numeric fields")
    if row["uid"] != 0 or row["gid"] != 0:
        raise Refusal("manual payload ownership is not root:root")
    if row["mode"] < 0 or row["mode"] > 0o7777 or row["size"] < 0 or row["size"] > MAX_FILE_BYTES:
        raise Refusal("manual payload mode/size is outside bound")
    if kind == "regular":
        digest = row.get("sha256")
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise Refusal("manual regular file lacks a valid SHA-256")
        return kind, row["mode"], row["uid"], row["gid"], row["size"], digest
    if kind == "symlink":
        target = row.get("link_target")
        validate_link_target(row["path"], target)
        return kind, row["mode"], row["uid"], row["gid"], 0, target
    return kind, row["mode"], row["uid"], row["gid"], 0, None


def _merge_payload_rows(payload: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, dict[str, Any]]]]:
    archive_rows = payload.get("archive_manual_payloads")
    if not isinstance(archive_rows, dict) or len(archive_rows) != EXPECTED_ARCHIVE_COUNT:
        raise Refusal("payload owner count mismatch")
    plan: dict[str, dict[str, Any]] = {}
    by_owner: dict[str, dict[str, dict[str, Any]]] = {}
    row_count = 0
    total_bytes = 0
    shared_paths = set()
    entry_types = {"directory": 0, "regular": 0, "symlink": 0}
    for owner_key, rows in archive_rows.items():
        if not isinstance(owner_key, str) or not isinstance(rows, list):
            raise Refusal("invalid payload owner record")
        owner_entries = {}
        for row in rows:
            if not isinstance(row, dict) or row.get("package") != owner_key.split("|", 1)[0]:
                raise Refusal("payload row package identity mismatch")
            path = row.get("path")
            if not isinstance(path, str) or normalize_tar_path(path) != path or not path.startswith("usr/share/man/"):
                raise Refusal("payload path is outside the canonical manual subtree")
            signature = _entry_signature(row)
            clean = dict(row)
            if path in owner_entries:
                raise Refusal("duplicate manual path within package payload")
            owner_entries[path] = clean
            if path in plan:
                shared_paths.add(path)
                if _entry_signature(plan[path]) != signature:
                    raise Refusal(f"conflicting package payloads at {path}")
            plan.setdefault(path, clean)
            row_count += 1
            entry_types[row["type"]] += 1
            if row["type"] == "regular":
                total_bytes += row["size"]
                if total_bytes > MAX_TOTAL_MANUAL_BYTES:
                    raise Refusal("aggregate manual payload exceeds bound")
        by_owner[owner_key] = owner_entries
    if row_count != EXPECTED_PAYLOAD_ROWS or payload.get("manual_payload_entry_count") != EXPECTED_PAYLOAD_ROWS:
        raise Refusal("payload entry count mismatch")
    unique_types = {kind: sum(1 for row in plan.values() if row["type"] == kind) for kind in entry_types}
    if entry_types != {"directory": 703, "regular": 2561, "symlink": 390}:
        raise Refusal("package entry-type counts differ from reviewed archive audit")
    if len(plan) != 3061 or len(shared_paths) != 84 or unique_types != {"directory": 110, "regular": 2561, "symlink": 390} or total_bytes != 8_598_389:
        raise Refusal("unique payload shape differs from reviewed archive audit")
    return plan, by_owner


def _status_identity_map(status_data: bytes) -> dict[tuple[str, str], tuple[str, str]]:
    if b"\x00" in status_data:
        raise Refusal("dpkg status contains NUL")
    result = {}
    for paragraph in status_data.decode("utf-8", "strict").split("\n\n"):
        fields = {}
        current = None
        for line in paragraph.splitlines():
            if line.startswith((" ", "\t")) and current:
                fields[current] += "\n" + line[1:]
            elif ":" in line:
                key, value = line.split(":", 1)
                current = key
                fields[key] = value.strip()
        if fields.get("Package") and fields.get("Status") == "install ok installed":
            name = fields["Package"]
            key = (name, fields.get("Architecture", ""))
            if key in result:
                raise Refusal("duplicate installed package identity in dpkg status")
            result[key] = (fields.get("Version", ""), fields["Status"])
    return result


def _open_dir(root_fd: int, parts: list[str], create: bool = False) -> int:
    fd = os.dup(root_fd)
    try:
        for part in parts:
            if part in ("", ".", "..") or "/" in part or "\\" in part:
                raise Refusal("unsafe path component")
            try:
                nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(part, 0o700, dir_fd=fd)
                nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=fd)
            os.close(fd)
            fd = nxt
        return fd
    except Exception:
        os.close(fd)
        raise


def _read_rel(root_fd: int, rel: str, cap: int = MAX_JSON_BYTES) -> bytes:
    parts = rel.split("/")
    parent = _open_dir(root_fd, parts[:-1])
    try:
        fd = os.open(parts[-1], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > cap:
                raise Refusal(f"not a bounded regular file: {rel}")
            out = bytearray()
            while True:
                block = os.read(fd, min(1024 * 1024, cap + 1 - len(out)))
                if not block:
                    break
                out.extend(block)
                if len(out) > cap:
                    raise Refusal(f"file exceeds bound: {rel}")
            after = os.fstat(fd)
            if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
            ) or len(out) != st.st_size:
                raise Refusal(f"file changed while read: {rel}")
            return bytes(out)
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def _readlink_rel(root_fd: int, rel: str) -> str:
    parts = rel.split("/")
    parent = _open_dir(root_fd, parts[:-1])
    try:
        return os.readlink(parts[-1], dir_fd=parent)
    finally:
        os.close(parent)


def _stat_rel(root_fd: int, rel: str) -> os.stat_result:
    parts = rel.split("/")
    parent = _open_dir(root_fd, parts[:-1])
    try:
        return os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
    finally:
        os.close(parent)


def _verify_root_state_files(root: Path) -> dict[str, str]:
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        policy = _read_rel(fd, "usr/sbin/policy-rc.d", cap=1024 * 1024)
        sources = _read_rel(fd, "etc/apt/sources.list.d/herizon-desktop.list", cap=1024 * 1024)
        key_target = _readlink_rel(fd, "usr/share/keyrings/debian-archive-keyring.gpg")
        if key_target != "debian-archive-keyring.pgp":
            raise Refusal("Debian keyring symlink target differs from pinned root")
        keyring = _read_rel(fd, "usr/share/keyrings/debian-archive-keyring.pgp", cap=16 * 1024 * 1024)
        state_modes = {}
        for rel, expected_mode in (
            ("usr/sbin/policy-rc.d", 0o755),
            ("etc/apt/sources.list.d/herizon-desktop.list", 0o644),
            ("usr/share/keyrings/debian-archive-keyring.pgp", 0o644),
            ("etc/dpkg/dpkg.cfg.d/docker", 0o644),
        ):
            st = _stat_rel(fd, rel)
            if not stat.S_ISREG(st.st_mode) or (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) != (0, 0, expected_mode):
                raise Refusal(f"root state file type/ownership/mode mismatch: {rel}")
            state_modes[rel] = {"uid": st.st_uid, "gid": st.st_gid, "mode": stat.S_IMODE(st.st_mode)}
        link_stat = _stat_rel(fd, "usr/share/keyrings/debian-archive-keyring.gpg")
        if not stat.S_ISLNK(link_stat.st_mode) or (link_stat.st_uid, link_stat.st_gid) != (0, 0):
            raise Refusal("Debian keyring symlink owner/type mismatch")
    finally:
        os.close(fd)
    hashes = {
        "policy_rc_sha256": _sha_bytes(policy),
        "apt_sources_sha256": _sha_bytes(sources),
        "keyring_target_sha256": _sha_bytes(keyring),
        "keyring_link_target": key_target,
        "modes": state_modes,
    }
    if hashes["policy_rc_sha256"] != POLICY_RC_SHA256:
        raise Refusal("policy-rc.d pin mismatch")
    if hashes["apt_sources_sha256"] != APT_SOURCES_SHA256:
        raise Refusal("active Debian source list pin mismatch")
    if hashes["keyring_target_sha256"] != KEYRING_TARGET_SHA256:
        raise Refusal("Debian keyring target pin mismatch")
    return hashes


def _snapshot_tree(root_fd: int, relative: str = "usr/share/man") -> dict[str, dict[str, Any]]:
    start_fd = _open_dir(root_fd, relative.split("/"))
    result: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    root_stat = os.fstat(start_fd)
    result[relative] = {
        "type": "directory",
        "mode": stat.S_IMODE(root_stat.st_mode),
        "uid": root_stat.st_uid,
        "gid": root_stat.st_gid,
    }

    def walk(fd: int, prefix: str) -> None:
        nonlocal total_bytes
        with os.scandir(fd) as iterator:
            entries = sorted(iterator, key=lambda x: x.name)
        for ent in entries:
            name = ent.name
            if name in ("", ".", "..") or "/" in name or "\\" in name:
                raise Refusal("unsafe directory entry during tree readback")
            rel = prefix + "/" + name
            st = ent.stat(follow_symlinks=False)
            base = {"type": None, "mode": stat.S_IMODE(st.st_mode), "uid": st.st_uid, "gid": st.st_gid}
            if stat.S_ISDIR(st.st_mode):
                base["type"] = "directory"
                result[rel] = base
                child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=fd)
                try:
                    walk(child_fd, rel)
                finally:
                    os.close(child_fd)
            elif stat.S_ISREG(st.st_mode):
                if st.st_size > MAX_FILE_BYTES:
                    raise Refusal("existing manual file exceeds readback bound")
                child = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=fd)
                h = hashlib.sha256()
                count = 0
                try:
                    before = os.fstat(child)
                    while True:
                        block = os.read(child, 1024 * 1024)
                        if not block:
                            break
                        count += len(block)
                        total_bytes += len(block)
                        if total_bytes > MAX_TREE_BYTES:
                            raise Refusal("manual tree exceeds readback size bound")
                        h.update(block)
                    after = os.fstat(child)
                    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns
                    ) or count != before.st_size:
                        raise Refusal("manual file changed during readback")
                    base.update({"type": "regular", "size": count, "sha256": h.hexdigest()})
                finally:
                    os.close(child)
                result[rel] = base
            elif stat.S_ISLNK(st.st_mode):
                target = os.readlink(name, dir_fd=fd)
                base.update({"type": "symlink", "target": target})
                result[rel] = base
            else:
                raise Refusal("unsupported special object in manual tree")
            if len(result) > MAX_TREE_ENTRIES:
                raise Refusal("manual tree entry count exceeds bound")

    try:
        walk(start_fd, relative)
    finally:
        os.close(start_fd)
    return result


def _expected_tree_row(row: dict[str, Any]) -> dict[str, Any]:
    out = {"type": row["type"], "mode": row["mode"], "uid": row["uid"], "gid": row["gid"]}
    if row["type"] == "regular":
        out.update({"size": row["size"], "sha256": row["sha256"]})
    elif row["type"] == "symlink":
        out["target"] = row["link_target"]
    return out


_APPROVED_MANUAL_DIRECTORY_NORMALIZATIONS = {
    "usr/share/man/man1", "usr/share/man/man5",
    "usr/share/man/man7", "usr/share/man/man8",
}


def _existing_directory_matches_plan(rel: str, existing: dict[str, Any], row: dict[str, Any]) -> bool:
    if not isinstance(existing, dict):
        return False
    if existing == _expected_tree_row(row):
        return True
    return (
        rel in _APPROVED_MANUAL_DIRECTORY_NORMALIZATIONS
        and row["type"] == "directory"
        and (row["uid"], row["gid"], row["mode"]) == (0, 0, 0o755)
        and (existing["type"], existing["uid"], existing["gid"], existing["mode"]) == ("directory", 0, 0, 0o775)
    )


def _existing_row(
    root_fd: int, rel: str, *, missing_planned_dirs: set[str] | None = None,
) -> dict[str, Any] | None:
    parts = rel.split("/")
    if missing_planned_dirs is None:
        parent = _open_dir(root_fd, parts[:-1])
    else:
        parent = os.dup(root_fd)
        try:
            prefix_parts = []
            for part in parts[:-1]:
                prefix_parts.append(part)
                prefix = "/".join(prefix_parts)
                if part in ("", ".", "..") or "/" in part or "\\" in part:
                    raise Refusal("unsafe path component")
                try:
                    nxt = os.open(
                        part, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent
                    )
                except FileNotFoundError as exc:
                    if prefix in missing_planned_dirs:
                        os.close(parent)
                        return None
                    raise Refusal(f"missing unplanned manual parent: {prefix}") from exc
                os.close(parent)
                parent = nxt
        except Exception:
            os.close(parent)
            raise
    try:
        try:
            st = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return None
        row = {"type": None, "mode": stat.S_IMODE(st.st_mode), "uid": st.st_uid, "gid": st.st_gid}
        if stat.S_ISDIR(st.st_mode):
            row["type"] = "directory"
        elif stat.S_ISREG(st.st_mode):
            row["type"] = "regular"
            if st.st_size > MAX_FILE_BYTES:
                raise Refusal("existing destination file exceeds bound")
            fd = os.open(parts[-1], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent)
            h = hashlib.sha256()
            count = 0
            try:
                before = os.fstat(fd)
                while True:
                    block = os.read(fd, 1024 * 1024)
                    if not block:
                        break
                    count += len(block)
                    h.update(block)
                after = os.fstat(fd)
                if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns
                ) or count != st.st_size:
                    raise Refusal("existing destination changed while read")
            finally:
                os.close(fd)
            row.update({"size": count, "sha256": h.hexdigest()})
        elif stat.S_ISLNK(st.st_mode):
            row["type"] = "symlink"
            row["target"] = os.readlink(parts[-1], dir_fd=parent)
        else:
            raise Refusal("unsupported existing destination object")
        return row
    finally:
        os.close(parent)


def _validate_plan(plan: dict[str, dict[str, Any]], file_contents: dict[str, bytes]) -> None:
    regular_paths = set()
    for path, row in plan.items():
        if normalize_tar_path(path) != path or not path.startswith("usr/share/man/"):
            raise Refusal("plan contains an out-of-scope path")
        _entry_signature({**row, "path": path})
        if row["type"] == "regular":
            regular_paths.add(path)
            data = file_contents.get(path)
            if not isinstance(data, bytes) or len(data) != row["size"] or _sha_bytes(data) != row["sha256"]:
                raise Refusal(f"payload bytes do not match pinned metadata: {path}")
        elif row["type"] == "symlink":
            validate_link_target(path, row.get("link_target"))
    if regular_paths != set(file_contents):
        raise Refusal("payload content set differs from regular-file plan")
    for path in plan:
        parent = posixpath.dirname(path)
        if parent == "usr/share/man":
            continue
        if parent not in plan or plan[parent]["type"] != "directory":
            raise Refusal(f"missing planned directory parent: {parent}")


def _updated_filter_config(old: bytes) -> bytes:
    if old.count(MANUAL_FILTER) != 1:
        raise Refusal("expected exactly one pinned manual path-exclude line")
    return old.replace(MANUAL_FILTER, b"", 1)


def _write_regular(root_fd: int, rel: str, data: bytes, row: dict[str, Any]) -> None:
    parts = rel.split("/")
    parent = _open_dir(root_fd, parts[:-1])
    fd = None
    created_stat = None
    try:
        fd = os.open(
            parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            row["mode"] | 0o600, dir_fd=parent,
        )
        created_stat = os.fstat(fd)
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise Refusal("short write while restoring manual payload")
            view = view[written:]
        os.fchown(fd, row["uid"], row["gid"])
        os.fchmod(fd, row["mode"])
        os.fsync(fd)
        os.fsync(parent)
    except Exception:
        if created_stat is not None:
            try:
                now = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
                if (now.st_dev, now.st_ino) == (created_stat.st_dev, created_stat.st_ino):
                    os.unlink(parts[-1], dir_fd=parent)
                    os.fsync(parent)
            except FileNotFoundError:
                pass
        raise
    finally:
        if fd is not None:
            os.close(fd)
        os.close(parent)


def _write_symlink(root_fd: int, rel: str, row: dict[str, Any]) -> None:
    parts = rel.split("/")
    parent = _open_dir(root_fd, parts[:-1])
    try:
        os.symlink(row["link_target"], parts[-1], dir_fd=parent)
        os.chown(parts[-1], row["uid"], row["gid"], dir_fd=parent, follow_symlinks=False)
        os.fsync(parent)
    finally:
        os.close(parent)


def _set_directory_metadata(root_fd: int, rel: str, row: dict[str, Any]) -> None:
    fd = _open_dir(root_fd, rel.split("/"))
    try:
        os.fchown(fd, row["uid"], row["gid"])
        os.fchmod(fd, row["mode"])
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_replace_config(root_fd: int, rel: str, expected_old: bytes, new: bytes) -> None:
    parts = rel.split("/")
    parent = _open_dir(root_fd, parts[:-1])
    temp_name = f".docker-manual-restore-{os.getpid()}-{time.monotonic_ns()}"
    try:
        old_fd = os.open(parts[-1], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent)
        try:
            old_st = os.fstat(old_fd)
            if (not stat.S_ISREG(old_st.st_mode) or old_st.st_uid != 0 or old_st.st_gid != 0
                    or stat.S_IMODE(old_st.st_mode) != 0o644):
                raise Refusal("dpkg filter config ownership/type changed")
            chunks = bytearray()
            while True:
                block = os.read(old_fd, 65536)
                if not block:
                    break
                chunks.extend(block)
                if len(chunks) > 1024 * 1024:
                    raise Refusal("dpkg filter config exceeds bound")
            if bytes(chunks) != expected_old:
                raise Refusal("dpkg filter config changed before atomic replacement")
        finally:
            os.close(old_fd)
        temp_fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=parent)
        try:
            view = memoryview(new)
            while view:
                n = os.write(temp_fd, view)
                if n <= 0:
                    raise Refusal("short write while preparing exact config update")
                view = view[n:]
            os.fchown(temp_fd, old_st.st_uid, old_st.st_gid)
            os.fchmod(temp_fd, stat.S_IMODE(old_st.st_mode))
            os.fsync(temp_fd)
        finally:
            os.close(temp_fd)
        os.replace(temp_name, parts[-1], src_dir_fd=parent, dst_dir_fd=parent)
        os.fsync(parent)
    except Exception:
        try:
            os.unlink(temp_name, dir_fd=parent)
        except FileNotFoundError:
            pass
        raise
    finally:
        os.close(parent)


def apply_manual_restore(
    *, root: Path, plan: dict[str, dict[str, Any]], file_contents: dict[str, bytes],
    config_rel: str, expected_config_sha256: str, status_rel: str,
    expected_status_sha256: str, expected_lists: dict[str, tuple[str, str]],
) -> dict[str, Any]:
    """Apply a fully prevalidated payload plan to a disposable root fixture."""
    if sys.platform != "linux" or not hasattr(os, "O_NOFOLLOW"):
        raise Refusal("manual restore requires Linux no-follow dirfd operations")
    root = Path(root)
    if root.is_symlink() or not root.is_dir() or str(root.resolve()) != str(root.absolute()):
        raise Refusal("root is missing, symlinked, or non-canonical")
    if os.geteuid() != 0:
        raise Refusal("restore helper must run as root")
    _validate_plan(plan, file_contents)
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        status_before = _read_rel(root_fd, status_rel, cap=32 * 1024 * 1024)
        if _sha_bytes(status_before) != expected_status_sha256:
            raise Refusal("dpkg status pin mismatch")
        status_stat = _stat_rel(root_fd, status_rel)
        if not stat.S_ISREG(status_stat.st_mode) or (status_stat.st_uid, status_stat.st_gid, stat.S_IMODE(status_stat.st_mode)) != (0, 0, 0o644):
            raise Refusal("dpkg status file type/owner/mode mismatch")
        config_before = _read_rel(root_fd, config_rel, cap=1024 * 1024)
        if _sha_bytes(config_before) != expected_config_sha256:
            raise Refusal("dpkg filter configuration pin mismatch")
        config_after = _updated_filter_config(config_before)
        list_before = {}
        for owner, (rel, digest) in expected_lists.items():
            data = _read_rel(root_fd, rel, cap=8 * 1024 * 1024)
            if _sha_bytes(data) != digest:
                raise Refusal(f"dpkg package file list pin mismatch: {owner}")
            list_before[owner] = (rel, digest)

        man_fd = _open_dir(root_fd, ["usr", "share", "man"])
        os.close(man_fd)
        before_tree = _snapshot_tree(root_fd)
        planned_paths = set(plan)
        planned_dirs = {path for path, row in plan.items() if row["type"] == "directory"}
        existing_rows = {}
        for path, row in plan.items():
            existing = _existing_row(root_fd, path, missing_planned_dirs=planned_dirs)
            existing_rows[path] = existing
            if existing is None:
                continue
            if row["type"] == "directory" and existing["type"] == "directory":
                if not _existing_directory_matches_plan(path, existing, row):
                    raise Refusal(f"foreign or mismatched existing directory metadata blocks restore: {path}")
                continue
            if existing != _expected_tree_row(row):
                raise Refusal(f"foreign or mismatched existing object blocks restore: {path}")
        for path in planned_paths:
            parts = path.split("/")
            for i in range(3, len(parts)):
                parent = "/".join(parts[:i])
                if parent in plan:
                    continue
                row = _existing_row(root_fd, parent)
                if row is None or row["type"] != "directory":
                    raise Refusal(f"unplanned/missing manual parent: {parent}")

        created = []
        created_directory_stats = {}
        dirs = sorted((p for p, r in plan.items() if r["type"] == "directory"), key=lambda x: (x.count("/"), x))
        for path in dirs:
            if existing_rows[path] is None:
                parent = _open_dir(root_fd, path.split("/")[:-1])
                try:
                    try:
                        os.mkdir(path.rsplit("/", 1)[1], plan[path]["mode"] | 0o700, dir_fd=parent)
                    except FileExistsError as exc:
                        raise Refusal(f"planned directory appeared concurrently: {path}") from exc
                    created_stat = os.stat(path.rsplit("/", 1)[1], dir_fd=parent, follow_symlinks=False)
                    if not stat.S_ISDIR(created_stat.st_mode):
                        raise Refusal(f"created planned directory changed type: {path}")
                    created_directory_stats[path] = (
                        created_stat.st_dev, created_stat.st_ino, stat.S_IMODE(created_stat.st_mode),
                        created_stat.st_uid, created_stat.st_gid,
                    )
                    created.append(path)
                    os.fsync(parent)
                finally:
                    os.close(parent)
            else:
                current = _existing_row(root_fd, path)
                if current != existing_rows[path]:
                    raise Refusal(f"planned directory changed concurrently: {path}")
        for path in sorted(p for p, r in plan.items() if r["type"] == "regular"):
            if existing_rows[path] is None:
                try:
                    _write_regular(root_fd, path, file_contents[path], plan[path])
                except FileExistsError as exc:
                    raise Refusal(f"planned regular file appeared concurrently: {path}") from exc
                created.append(path)
            else:
                if _existing_row(root_fd, path) != existing_rows[path]:
                    raise Refusal(f"planned regular file changed concurrently: {path}")
        for path in sorted(p for p, r in plan.items() if r["type"] == "symlink"):
            if existing_rows[path] is None:
                try:
                    _write_symlink(root_fd, path, plan[path])
                except FileExistsError as exc:
                    raise Refusal(f"planned symlink appeared concurrently: {path}") from exc
                created.append(path)
            else:
                if _existing_row(root_fd, path) != existing_rows[path]:
                    raise Refusal(f"planned symlink changed concurrently: {path}")
        for path in reversed(dirs):
            existing = _existing_row(root_fd, path)
            initial = existing_rows[path]
            if initial is None:
                directory_fd = _open_dir(root_fd, path.split("/"))
                try:
                    now = os.fstat(directory_fd)
                    actual = (now.st_dev, now.st_ino, stat.S_IMODE(now.st_mode), now.st_uid, now.st_gid)
                finally:
                    os.close(directory_fd)
                if actual != created_directory_stats.get(path):
                    raise Refusal(f"created planned directory changed concurrently: {path}")
            elif existing != initial:
                raise Refusal(f"planned directory metadata changed concurrently: {path}")
            if existing != _expected_tree_row(plan[path]):
                if initial is not None and not _existing_directory_matches_plan(path, existing, plan[path]):
                    raise Refusal(f"planned directory metadata changed concurrently: {path}")
                _set_directory_metadata(root_fd, path, plan[path])

        after_tree_preconfig = _snapshot_tree(root_fd)
        if any(path not in planned_paths for path in set(before_tree) ^ set(after_tree_preconfig)):
            raise Refusal("unexpected manual tree path changed")
        for path, row in plan.items():
            if after_tree_preconfig.get(path) != _expected_tree_row(row):
                raise Refusal(f"restored payload readback mismatch: {path}")
        for path in set(before_tree) - planned_paths:
            if before_tree[path] != after_tree_preconfig[path]:
                raise Refusal(f"off-plan manual path changed: {path}")
        if _read_rel(root_fd, status_rel, cap=32 * 1024 * 1024) != status_before:
            raise Refusal("dpkg status changed during manual-only restore")
        for owner, (rel, digest) in list_before.items():
            if _sha_bytes(_read_rel(root_fd, rel, cap=8 * 1024 * 1024)) != digest:
                raise Refusal(f"dpkg package file list changed during restore: {owner}")

        # Remove the dpkg exclusion only after all payload and package-db checks pass.
        _atomic_replace_config(root_fd, config_rel, config_before, config_after)
        config_readback = _read_rel(root_fd, config_rel, cap=1024 * 1024)
        if config_readback != config_after or MANUAL_FILTER in config_readback:
            raise Refusal("exact dpkg manual exclusion removal readback failed")
        status_after = _read_rel(root_fd, status_rel, cap=32 * 1024 * 1024)
        if status_after != status_before:
            raise Refusal("dpkg status changed after manual-only restore")
        list_after = {}
        for owner, (rel, digest) in list_before.items():
            actual = _sha_bytes(_read_rel(root_fd, rel, cap=8 * 1024 * 1024))
            if actual != digest:
                raise Refusal(f"dpkg package file list changed after restore: {owner}")
            list_after[owner] = actual
        after_tree = _snapshot_tree(root_fd)
        if after_tree != after_tree_preconfig:
            raise Refusal("manual tree changed after its verified readback")
        changed = sorted(p for p in set(before_tree) | set(after_tree) if before_tree.get(p) != after_tree.get(p))
        if any(p not in planned_paths for p in changed):
            raise Refusal("post-readback found an off-plan manual-tree change")
        return {
            "status": "MANUAL_ONLY_RESTORE_VERIFIED",
            "acceptance": "NOT_CHECKED",
            "created_paths": sorted(created),
            "created_count": len(created),
            "planned_unique_paths": len(plan),
            "manual_tree_before": before_tree,
            "manual_tree_after": after_tree,
            "manual_tree_changed_paths": changed,
            "status_sha256_before": _sha_bytes(status_before),
            "status_sha256_after": _sha_bytes(status_after),
            "package_lists_before_sha256": {k: v[1] for k, v in list_before.items()},
            "package_lists_after_sha256": list_after,
            "docker_config_sha256_before": expected_config_sha256,
            "docker_config_sha256_after": _sha_bytes(config_readback),
            "docker_config_change": "removed exactly one path-exclude /usr/share/man/* line",
            "package_state_modified": False,
            "services_modified": False,
            "files_written_outside_usr_share_man": [config_rel],
        }
    finally:
        os.close(root_fd)


def _read_deb_identity(path: Path) -> tuple[str, str, str]:
    proc = subprocess.run(
        ["/usr/bin/dpkg-deb", "-f", str(path), "Package", "Version", "Architecture"],
        check=False, capture_output=True, text=True, timeout=30,
        env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"},
    )
    if proc.returncode != 0 or proc.stderr:
        raise Refusal(f"dpkg-deb identity read failed: {path.name}")
    lines = proc.stdout.splitlines()
    if len(lines) != 3 or any(not line for line in lines):
        raise Refusal(f"malformed dpkg-deb identity: {path.name}")
    values = []
    for label, line in zip(("Package", "Version", "Architecture"), lines):
        prefix = f"{label}: "
        if not line.startswith(prefix):
            raise Refusal(f"dpkg-deb identity label differs: {path.name}")
        value = line[len(prefix):]
        if not value or value != value.strip() or any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in value):
            raise Refusal(f"dpkg-deb identity value is empty or malformed: {path.name}")
        values.append(value)
    return values[0], values[1], values[2]


def _verify_archive_file(path: Path, expected_sha256: str, expected_bytes: int) -> tuple[str, int]:
    if path.is_symlink() or not path.is_file():
        raise Refusal(f"archive is missing, non-regular, or symlinked: {path.name}")
    if type(expected_bytes) is not int or expected_bytes <= 0 or expected_bytes > MAX_ARCHIVE_BYTES:
        raise Refusal(f"archive receipt bytes are not a positive bounded integer: {path.name}")
    digest, size = _sha_file(path, cap=MAX_ARCHIVE_BYTES)
    if digest != expected_sha256 or size != expected_bytes:
        raise Refusal(f"archive bytes differ from signed receipt: {path.name}")
    return digest, size


def _archive_members(path: Path, expected: dict[str, dict[str, Any]], *, collect_bytes: bool) -> dict[str, bytes]:
    proc = subprocess.Popen(
        ["/usr/bin/dpkg-deb", "--fsys-tarfile", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"},
        start_new_session=True,
    )
    assert proc.stdout is not None
    killed = threading.Event()

    def kill_on_deadline():
        killed.set()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    timer = threading.Timer(PACKAGE_SCAN_TIMEOUT_SECONDS, kill_on_deadline)
    timer.daemon = True
    timer.start()
    seen = set()
    contents = {}
    members = 0
    total = 0
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
            for member in archive:
                members += 1
                if members > MAX_TAR_MEMBERS_PER_PACKAGE:
                    raise Refusal(f"tar member count exceeded: {path.name}")
                normalized = normalize_tar_path(member.name)
                if not normalized or not normalized.startswith("usr/share/man/"):
                    continue
                if normalized in seen:
                    raise Refusal(f"duplicate manual tar member: {normalized}")
                seen.add(normalized)
                row = expected.get(normalized)
                if row is None:
                    raise Refusal(f"archive has unlisted manual path: {normalized}")
                if member.isdir():
                    kind = "directory"
                elif member.isreg():
                    kind = "regular"
                elif member.issym():
                    kind = "symlink"
                else:
                    raise Refusal(f"unsupported manual tar object: {normalized}")
                signature = _entry_signature(row)
                actual_head = (kind, stat.S_IMODE(member.mode), member.uid, member.gid)
                if actual_head != signature[:4]:
                    raise Refusal(f"archive type/mode/owner mismatch: {normalized}")
                if kind == "directory":
                    if member.size != 0:
                        raise Refusal(f"directory has nonzero tar size: {normalized}")
                elif kind == "symlink":
                    if member.linkname != row["link_target"]:
                        raise Refusal(f"symlink target mismatch: {normalized}")
                    validate_link_target(normalized, member.linkname)
                else:
                    if member.size != row["size"]:
                        raise Refusal(f"file size mismatch: {normalized}")
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise Refusal(f"regular tar member has no content: {normalized}")
                    digest = hashlib.sha256()
                    data = bytearray() if collect_bytes else None
                    count = 0
                    with stream:
                        while True:
                            block = stream.read(65536)
                            if not block:
                                break
                            count += len(block)
                            total += len(block)
                            if count > MAX_FILE_BYTES or total > MAX_TOTAL_MANUAL_BYTES:
                                raise Refusal("archive manual content exceeded bound")
                            digest.update(block)
                            if data is not None:
                                data.extend(block)
                    if count != row["size"] or digest.hexdigest() != row["sha256"]:
                        raise Refusal(f"archive content SHA/size mismatch: {normalized}")
                    if data is not None:
                        contents[normalized] = bytes(data)
        timer.cancel()
        stderr = proc.stderr.read(65536) if proc.stderr else b""
        rc = proc.wait(timeout=10)
        if killed.is_set() or rc != 0 or stderr:
            raise Refusal(f"dpkg-deb tar stream failed for {path.name}")
    except Exception:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        raise
    finally:
        timer.cancel()
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()
    if seen != set(expected):
        missing = sorted(set(expected) - seen)[:3]
        raise Refusal(f"archive manual member set mismatch: {path.name}: {missing}")
    return contents


def _validate_root_binding(binding: dict[str, Any], args, root_path: str) -> None:
    if binding.get("root_path") != root_path or binding.get("filesystem") != "ext4":
        raise Refusal("root binding does not identify the pinned ext4 builder root")
    if args.expected_root_uuid != EXPECTED_ROOT_UUID or binding.get("mount_uuid") != EXPECTED_ROOT_UUID:
        raise Refusal("mounted root UUID does not match explicit operator pin")
    if args.expected_backing_image_path != EXPECTED_IMAGE_PATH or binding.get("backing_image_path") != EXPECTED_IMAGE_PATH:
        raise Refusal("backing image identity does not match explicit operator pin")
    if args.expected_backing_image_bytes != EXPECTED_IMAGE_BYTES or binding.get("backing_image_bytes") != EXPECTED_IMAGE_BYTES:
        raise Refusal("backing image size does not match explicit operator pin")
    if binding.get("mount_target") != EXPECTED_MOUNT_TARGET:
        raise Refusal("mounted volume target does not match exact D90456 volume mount")
    try:
        relative_root = Path(root_path).relative_to(Path(EXPECTED_MOUNT_TARGET))
    except ValueError as exc:
        raise Refusal("pinned builder root is outside the mounted D90456 volume") from exc
    if relative_root != Path("final-builder-root-20261009T90456Z"):
        raise Refusal("pinned builder root is not the exact directory on the mounted volume")
    for key, expected in (
        ("dpkg_status_sha256", STATUS_SHA256),
        ("policy_rc_sha256", POLICY_RC_SHA256),
        ("docker_config_sha256", DOCKER_CONFIG_SHA256),
        ("apt_sources_sha256", APT_SOURCES_SHA256),
    ):
        if binding.get(key) != expected:
            raise Refusal(f"root binding {key} differs from exact pre-restore pin")


def _prepare_inputs(args):
    owner = _read_pinned_json(Path(args.owner_audit), OWNER_AUDIT_SHA256)
    download = _read_pinned_json(Path(args.download_receipt), DOWNLOAD_RECEIPT_SHA256)
    payload = _read_pinned_json(Path(args.payload_report), PAYLOAD_REPORT_SHA256)
    coverage = _read_pinned_json(Path(args.coverage_report), COVERAGE_REPORT_SHA256)
    binding = _read_pinned_json(Path(args.root_binding), args.root_binding_sha256)
    root_path = str(Path(args.root).resolve())
    if root_path != EXPECTED_ROOT or owner["freshD90456"]["root"] != EXPECTED_ROOT:
        raise Refusal("target root is not the reviewed fresh D90456 clone")
    _validate_root_binding(binding, args, root_path)
    fresh = owner["freshD90456"]
    if fresh["status_sha256"] != STATUS_SHA256 or fresh["docker_cfg_sha256"] != DOCKER_CONFIG_SHA256:
        raise Refusal("owner audit root state pins differ from reviewed values")
    if fresh["missing_manual_owner_packages"] != EXPECTED_ARCHIVE_COUNT or fresh["manual_file_paths_listed"] != 3390:
        raise Refusal("owner audit manual-page scope differs from reviewed cohort")
    if download.get("schema") != "herizon.manual-signed-archives.v1" or download.get("status") != "EXACT_SIGNED_ARCHIVES_DOWNLOADED":
        raise Refusal("download receipt is not the verified exact cohort")
    if download.get("coverage_sha256") != COVERAGE_REPORT_SHA256 or download.get("owner_audit_sha256") != OWNER_AUDIT_SHA256:
        raise Refusal("download receipt provenance pin mismatch")
    if download.get("root") != EXPECTED_ROOT or download.get("acceptance") != "NOT_CHECKED":
        raise Refusal("download receipt target/acceptance boundary mismatch")
    if download.get("dpkg_status_sha256") != STATUS_SHA256 or download.get("dpkg_exclusion_config_sha256") != DOCKER_CONFIG_SHA256:
        raise Refusal("download receipt root-state pin mismatch")
    if download.get("downloaded_archive_count") != EXPECTED_ARCHIVE_COUNT or download.get("downloaded_archive_bytes") != EXPECTED_ARCHIVE_BYTES:
        raise Refusal("download receipt cohort size mismatch")
    if download.get("package_state_modified") is not False or download.get("builder_root_modified") is not False:
        raise Refusal("download receipt reports a mutation")
    if payload.get("schema") != "herizon.manual-package-payload-readback.v1" or payload.get("status") != "ARCHIVE_MANUAL_PAYLOAD_MATCHES_INSTALLED_LISTS":
        raise Refusal("archive payload inspection was not an exact read-only match")
    if payload.get("root") != EXPECTED_ROOT or payload.get("owner_audit_sha256") != OWNER_AUDIT_SHA256 or payload.get("download_receipt_sha256") != DOWNLOAD_RECEIPT_SHA256:
        raise Refusal("payload inspection provenance mismatch")
    if payload.get("acceptance") != "NOT_CHECKED":
        raise Refusal("payload report must remain a non-acceptance readback")
    if payload.get("dpkg_status_sha256") != STATUS_SHA256 or payload.get("dpkg_exclusion_config_sha256") != DOCKER_CONFIG_SHA256:
        raise Refusal("payload inspection root-state mismatch")
    if payload.get("manual_payload_paths_match_installed_dpkg_lists") is not True or payload.get("manual_payload_restored") is not False or payload.get("package_state_modified") is not False or payload.get("builder_root_modified") is not False:
        raise Refusal("payload inspection is not a read-only exact match")
    if coverage.get("schema") != "herizon.manual-current-index-coverage.v1" or coverage.get("status") != "FRESH_SIGNED_INDEXES_VERIFIED":
        raise Refusal("signed metadata coverage is not verified")
    if coverage.get("owner_audit_sha256") != OWNER_AUDIT_SHA256 or coverage.get("keyring_sha256") != KEYRING_TARGET_SHA256 or coverage.get("fresh_signed_exact_row_count") != EXPECTED_ARCHIVE_COUNT:
        raise Refusal("signed metadata coverage provenance mismatch")
    if coverage.get("root") != EXPECTED_ROOT or coverage.get("acceptance") != "NOT_CHECKED":
        raise Refusal("signed coverage target/acceptance boundary mismatch")
    if coverage.get("missing_fresh_exact_row_count") != 0 or coverage.get("package_archives_downloaded") is not False or coverage.get("archives_downloaded") != 0:
        raise Refusal("signed metadata does not cover the whole current cohort")

    required = fresh["required_exact_same_version_restore_cohort"]
    expected_by_key = {f"{x['package']}|{x['version']}|{x['architecture']}": x for x in required}
    if len(expected_by_key) != EXPECTED_ARCHIVE_COUNT:
        raise Refusal("owner audit identity set is not unique")
    signed_rows = {x["owner_key"]: x for x in coverage.get("fresh_signed_exact_rows", [])}
    archive_rows = download.get("archives", {})
    if set(expected_by_key) != set(signed_rows) or set(expected_by_key) != set(archive_rows) or set(expected_by_key) != set(payload["archive_manual_payloads"]):
        raise Refusal("cohort identities differ across owner, signed index, archive, and payload inputs")
    if len(coverage.get("fresh_metadata", [])) != 3:
        raise Refusal("expected exactly three fresh signed Debian metadata suites")
    for metadata in coverage["fresh_metadata"]:
        if metadata.get("kind") != "fresh" or metadata.get("suite") not in {"trixie", "trixie-security", "trixie-backports"}:
            raise Refusal("unexpected signed metadata suite")
        if metadata.get("valid_until"):
            from email.utils import parsedate_to_datetime
            if parsedate_to_datetime(metadata["valid_until"]).timestamp() < time.time():
                raise Refusal("signed metadata Valid-Until has expired")
    root = Path(args.root)
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        status_data = _read_rel(root_fd, "var/lib/dpkg/status", cap=32 * 1024 * 1024)
    finally:
        os.close(root_fd)
    if _sha_bytes(status_data) != STATUS_SHA256:
        raise Refusal("current dpkg status does not match pinned baseline")
    installed = _status_identity_map(status_data)
    for key, item in expected_by_key.items():
        package, version, arch = key.split("|", 2)
        if installed.get((package, arch)) != (version, "install ok installed"):
            raise Refusal(f"installed package identity drift: {package}")
        signed = signed_rows[key]
        row = archive_rows[key]
        x = row["archive"]
        identity = [package, version, arch]
        if (signed.get("identity") != identity
                or signed.get("sha256") != item["sha256"]
                or signed.get("bytes") != item["size"]
                or not any(
                    equiv.get("filename") == item["filename"]
                    and equiv.get("sha256") == item["sha256"]
                    and equiv.get("bytes") == item["size"]
                    and equiv.get("metadata_kind") == "fresh"
                    and equiv.get("suite") in {"trixie", "trixie-security", "trixie-backports"}
                    for equiv in signed.get("equivalent_signed_rows", [])
                )
                or signed.get("suite") not in {"trixie", "trixie-security", "trixie-backports"}):
            raise Refusal(f"signed Packages identity/hash differs: {package}")
        if x.get("sha256") != item["sha256"] or x.get("bytes") != item["size"] or row.get("expected_sha256") != item["sha256"] or row.get("expected_bytes") != item["size"]:
            raise Refusal(f"download archive pin differs: {package}")
        if (row.get("identity") != identity
                or row.get("dpkg_deb_identity") != {"Package": package, "Version": version, "Architecture": arch}
                or row.get("signed_filename") != signed.get("filename")
                or row.get("metadata_kind") != "fresh"
                or row.get("suite") != signed.get("suite")):
            raise Refusal(f"downloaded DEB identity differs: {package}")
    plan, by_owner = _merge_payload_rows(payload)
    archive_dir = Path(args.archive_dir)
    if str(archive_dir.resolve()) != EXPECTED_ARCHIVE_DIR:
        raise Refusal("archive directory is not the exact approved D download leaf")
    if archive_dir.is_symlink() or not archive_dir.is_dir():
        raise Refusal("archive directory is missing or symlinked")
    expected_archive_names = set(download.get("archive_output_filenames", []))
    if len(expected_archive_names) != EXPECTED_ARCHIVE_COUNT or set(os.listdir(archive_dir)) != expected_archive_names:
        raise Refusal("archive directory member set differs from the pinned 189-file receipt")
    archives = {}
    for key, receipt in archive_rows.items():
        archive = receipt["archive"]
        name = Path(archive["path"]).name
        if str(Path(archive["path"]).parent) != EXPECTED_ARCHIVE_DIR:
            raise Refusal(f"signed archive receipt path is outside the exact archive directory: {name}")
        path = archive_dir / name
        _verify_archive_file(path, archive["sha256"], archive["bytes"])
        package, version, arch = key.split("|", 2)
        if _read_deb_identity(path) != (package, version, arch):
            raise Refusal(f"DEB control identity mismatch: {name}")
        archives[key] = path
    return owner, download, payload, coverage, binding, fresh, expected_by_key, plan, by_owner, archives


def _scan_all_archives(archives, by_owner, *, collect_bytes: bool):
    all_content = {}
    for owner_key, archive_path in archives.items():
        content = _archive_members(archive_path, by_owner[owner_key], collect_bytes=collect_bytes)
        for path, data in content.items():
            if path in all_content and all_content[path] != data:
                raise Refusal(f"shared manual path has conflicting bytes: {path}")
            all_content[path] = data
    if collect_bytes:
        expected = {p for entries in by_owner.values() for p, row in entries.items() if row["type"] == "regular"}
        if set(all_content) != expected:
            raise Refusal("archive regular payload union differs from inspected paths")
    return all_content


def _write_receipt(path: Path, receipt: dict[str, Any]) -> None:
    path = Path(path)
    if (path.exists() or path.is_symlink() or not path.parent.is_dir() or path.parent.is_symlink()
            or str(path.parent.resolve()) != str(path.parent.absolute())):
        raise Refusal("receipt path already exists or parent is unavailable")
    data = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        view = memoryview(data)
        while view:
            n = os.write(fd, view)
            if n <= 0:
                raise Refusal("short write of restore receipt")
            view = view[n:]
        os.fsync(fd)
    finally:
        os.close(fd)
    dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _read_owner_lists(root: Path, expected_by_key, by_owner) -> dict[str, tuple[str, str]]:
    expected_lists = {}
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for package_key in expected_by_key:
            name, _, arch = package_key.split("|", 2)
            candidates = [f"var/lib/dpkg/info/{name}.list", f"var/lib/dpkg/info/{name}:{arch}.list"]
            found = []
            for candidate in candidates:
                try:
                    found.append((candidate, _read_rel(root_fd, candidate, cap=8 * 1024 * 1024)))
                except FileNotFoundError:
                    continue
            if len(found) != 1:
                raise Refusal(f"expected one architecture-qualified dpkg list for {name}")
            rel, data = found[0]
            listed = {line.lstrip("/") for line in data.decode("utf-8", "strict").splitlines() if line.startswith("/usr/share/man/")}
            if listed != set(by_owner[package_key]):
                raise Refusal(f"installed dpkg manual list differs from package payload: {name}")
            expected_lists[package_key] = (rel, _sha_bytes(data))
    finally:
        os.close(root_fd)
    return expected_lists


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--root-binding", required=True)
    parser.add_argument("--root-binding-sha256", required=True)
    parser.add_argument("--expected-root-uuid", required=True)
    parser.add_argument("--expected-backing-image-path", required=True)
    parser.add_argument("--expected-backing-image-bytes", type=int, required=True)
    parser.add_argument("--owner-audit", required=True)
    parser.add_argument("--download-receipt", required=True)
    parser.add_argument("--coverage-report", required=True)
    parser.add_argument("--payload-report", required=True)
    parser.add_argument("--archive-dir", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--apply", action="store_true", help="required explicit authorization to write the exact manual payload")
    parser.add_argument("--confirm-target-root", required=True, help="must exactly equal the pinned fresh root path")
    args = parser.parse_args(argv)
    try:
        if not args.apply:
            raise Refusal("--apply is required; no implicit restoration")
        if args.confirm_target_root != EXPECTED_ROOT or args.root != EXPECTED_ROOT:
            raise Refusal("explicit target confirmation does not match the fresh D90456 root")
        if sys.platform != "linux" or os.geteuid() != 0:
            raise Refusal("helper requires root on Linux")
        root = Path(args.root)
        if root.is_symlink() or not root.is_dir() or str(root.resolve()) != EXPECTED_ROOT:
            raise Refusal("target root path is not the exact pinned fresh clone")
        report_path = Path(args.report)
        if (report_path.exists() or report_path.is_symlink() or not report_path.parent.is_dir()
                or report_path.parent.is_symlink()
                or str(report_path.parent.resolve()) != str(report_path.parent.absolute())
                or root in report_path.resolve().parents):
            raise Refusal("report destination must be a fresh, canonical path outside the builder root")
        state_files_before = _verify_root_state_files(root)
        (_, download, payload, coverage, _, _, expected_by_key,
         plan, by_owner, archives) = _prepare_inputs(args)
        content = _scan_all_archives(archives, by_owner, collect_bytes=True)
        regular_plan_paths = {p for p, row in plan.items() if row["type"] == "regular"}
        if set(content) != regular_plan_paths:
            raise Refusal("verified archive content does not exactly match merged payload plan")
        expected_lists = _read_owner_lists(root, expected_by_key, by_owner)
        config_rel = "etc/dpkg/dpkg.cfg.d/docker"
        status_rel = "var/lib/dpkg/status"
        if _sha_file(root / config_rel, cap=1024 * 1024)[0] != DOCKER_CONFIG_SHA256:
            raise Refusal("fresh root Docker config is no longer the pinned reviewed file")
        result = apply_manual_restore(
            root=root, plan=plan, file_contents=content,
            config_rel=config_rel, expected_config_sha256=DOCKER_CONFIG_SHA256,
            status_rel=status_rel, expected_status_sha256=STATUS_SHA256,
            expected_lists=expected_lists,
        )
        state_files_after = _verify_root_state_files(root)
        if state_files_after != state_files_before:
            raise Refusal("manual restore changed package policy, apt sources, or keyring")
        result.update({
            "schema": "herizon.manual-only-restore.v1",
            "root": EXPECTED_ROOT,
            "root_uuid": args.expected_root_uuid,
            "backing_image_path": args.expected_backing_image_path,
            "backing_image_bytes": args.expected_backing_image_bytes,
            "root_state_files_before_after": state_files_before,
            "owner_audit_sha256": OWNER_AUDIT_SHA256,
            "download_receipt_sha256": DOWNLOAD_RECEIPT_SHA256,
            "coverage_report_sha256": COVERAGE_REPORT_SHA256,
            "payload_report_sha256": PAYLOAD_REPORT_SHA256,
            "archive_count": EXPECTED_ARCHIVE_COUNT,
            "archive_total_bytes": EXPECTED_ARCHIVE_BYTES,
            "archive_manual_entry_count": EXPECTED_PAYLOAD_ROWS,
            "archive_unique_paths": len(plan),
            "signed_metadata_dates": [m.get("release_date") for m in coverage["fresh_metadata"]],
            "status_sha256": STATUS_SHA256,
            "acceptance": "NOT_CHECKED",
            "installed_assistance_acceptance": "NOT_CHECKED",
        })
        _write_receipt(Path(args.report), result)
        print(json.dumps({"status": result["status"], "report": args.report, "created_count": result["created_count"]}, sort_keys=True))
        return 0
    except (Refusal, OSError, subprocess.SubprocessError, tarfile.TarError, ValueError) as exc:
        print(f"MANUAL_RESTORE_REFUSED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
