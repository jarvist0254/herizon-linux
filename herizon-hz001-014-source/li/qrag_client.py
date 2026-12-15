"""Bounded Factory Q-RAG discovery with fresh, policy-safe disk verification."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
from typing import Any
from urllib import error, request
from urllib.parse import urlparse

READY_URL = "http://127.0.0.1:8765/health/ready"
SEARCH_URL = "http://127.0.0.1:8765/v1/search"
HTTP_TIMEOUT_SECONDS = 2.0
SEARCH_TIMEOUT_SECONDS = 10.0
HTTP_BODY_CAP = 262_144
QRAG_LIMIT = 5
CANDIDATE_CAP = 64
MANIFEST_ROW_CAP = 100_000
MANIFEST_CANDIDATE_CAP = 64
MANIFEST_TIME_CAP_SECONDS = 2.0
LIVE_DIRECTORY_CAP = 128
LIVE_FILE_CAP = 256
LIVE_BYTE_CAP = 2_000_000
LIVE_TIME_CAP_SECONDS = 2.0
FILE_BYTE_CAP = 1_000_000
EXCERPT_CAP = 500

_SENSITIVE_VALUE = re.compile(r"(?:\b(?:password|passwd|secret|api[_-]?key|token|authorization)\s*[:=]\s*\S+|\bbearer\s+[A-Za-z0-9._-]{20,}|\bsk-[A-Za-z0-9]{16,}|\bAKIA[0-9A-Z]{16}\b|-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----)", re.I)
_SECRET_PATH = re.compile(r"(?:^|[\\/])(?:\.env(?:[.\\/]|$)|\.ssh(?:[\\/]|$)|\.gnupg(?:[\\/]|$)|secrets?(?:[\\/]|$)|credentials?(?:[\\/]|$))|(?:token|secret|password|credential|private[_-]?key|api[_-]?key)|\.(?:pem|key|p12|pfx|kdbx)$", re.I)
_GENERATED_DIR = frozenset({"__pycache__", ".git", ".venv", "node_modules", "dist", "build"})
_TEXT_EXTENSIONS = frozenset({".md", ".txt", ".py", ".json", ".yaml", ".yml", ".ps1", ".csv"})
_DENY_ROOT_TEXT = (r"E:\vfai-x_3.5_9b", r"E:\python_gpu\factory_control\secrets", r"E:\python_gpu\factory_control\messages")
_LAST_SUMMARY: dict[str, Any] = {"qrag": "not_checked", "last_status": "not_checked", "truth": "NOT_CHECKED"}
_WINDOWS_CURL = Path("/mnt/c/Windows/System32/curl.exe")


@dataclass(frozen=True)
class QragHit:
    path: str
    sha256: str = ""
    byte_size: int | None = None
    mtime_ns: int | None = None
    line_start: int | None = None
    line_end: int | None = None
    excerpt: str = ""
    record_id: str | None = None
    generation_id: str | None = None
    match_reasons: tuple[str, ...] = ()
    stale_status: str | None = None
    source: str = "qrag_historical"


@dataclass(frozen=True)
class DiscoveryResult:
    query: str
    status: str
    truth: str
    hits: tuple[QragHit, ...] = ()
    skipped_hits: tuple[QragHit, ...] = ()
    source_chain: tuple[str, ...] = ()
    qrag_ready: bool | None = None
    qrag_outcome: str = "not_checked"
    qrag_status: str | None = None
    qrag_truth: str | None = None
    qrag_bound: dict[str, Any] = field(default_factory=dict)
    manifest_generation: str | None = None
    manifest_bound: dict[str, Any] = field(default_factory=dict)
    live_search_root: str | None = None
    live_search_bound: dict[str, Any] = field(default_factory=dict)
    skipped_reasons: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    elapsed_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _windows_loopback_json(method: str, url: str, data: bytes | None) -> tuple[int, dict[str, Any]]:
    """Bridge WSL to a service intentionally bound to Windows loopback only."""
    parsed = urlparse(url)
    if (parsed.scheme, parsed.hostname, parsed.port) != ("http", "127.0.0.1", 8765):
        raise ValueError("Windows loopback bridge is restricted to Q-RAG")
    if not _WINDOWS_CURL.is_file():
        raise error.URLError("Windows loopback bridge is unavailable")
    timeout = SEARCH_TIMEOUT_SECONDS if url == SEARCH_URL else 5.0
    command = [str(_WINDOWS_CURL), "--silent", "--show-error", "--max-time",
               str(timeout), "--request", method, "--write-out", "\n%{http_code}"]
    if data is not None:
        command.extend(["--header", "Content-Type: application/json", "--data-binary", "@-"])
    command.append(url)
    try:
        completed = subprocess.run(command, input=data, capture_output=True,
                                   timeout=timeout + 1, check=False)
    except subprocess.TimeoutExpired as exc:
        raise error.URLError("Windows loopback bridge timed out") from exc
    if completed.returncode != 0:
        raise error.URLError("Windows loopback bridge request failed")
    try:
        raw, status = completed.stdout.rsplit(b"\n", 1)
        code = int(status)
    except (ValueError, TypeError) as exc:
        raise error.URLError("Windows loopback bridge returned an invalid status") from exc
    if len(raw) > HTTP_BODY_CAP:
        return code, {"status": "BODY_TOO_LARGE"}
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return code, {"status": "INVALID_JSON"}
    return code, decoded if isinstance(decoded, dict) else {"status": "INVALID_JSON"}


def _http_json(method: str, url: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
    req = request.Request(url, data=data, method=method, headers={} if data is None else {"Content-Type": "application/json"})
    try:
        with request.urlopen(req, timeout=SEARCH_TIMEOUT_SECONDS if url == SEARCH_URL else HTTP_TIMEOUT_SECONDS) as response:
            raw, code = response.read(HTTP_BODY_CAP + 1), int(response.status)
    except error.HTTPError as exc:
        raw, code = exc.read(HTTP_BODY_CAP + 1), int(exc.code)
    except (OSError, error.URLError):
        return _windows_loopback_json(method, url, data)
    if len(raw) > HTTP_BODY_CAP:
        return code, {"status": "BODY_TOO_LARGE"}
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return code, {"status": "INVALID_JSON"}
    return code, decoded if isinstance(decoded, dict) else {"status": "INVALID_JSON"}


def _is_mount(path: Path) -> bool:
    try:
        return path.is_mount()
    except (NotImplementedError, AttributeError, OSError):
        return path.parent == path or str(path).rstrip("\\/") in ("/", "\\") or bool(re.fullmatch(r"[A-Za-z]:[\\/]*", str(path)))


def _path_from_text(value: str) -> Path:
    match = re.match(r"^([A-Za-z]):[\\/](.*)$", value)
    return Path("/mnt") / match.group(1).lower() / match.group(2).replace("\\", "/") if match else Path(value)


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _is_denied(path: Path) -> bool:
    for text in _DENY_ROOT_TEXT:
        target = Path(text) if (os.name == "nt" and Path(text).drive) else _path_from_text(text)
        if _inside(path, target.resolve()):
            return True
    return False


def _root(value: str | Path, label: str) -> Path:
    raw = str(value)
    if raw.startswith(("\\\\", "//")) or raw.lower().startswith(("\\\\.\\", "\\\\?\\")):
        raise ValueError(f"{label} must not be a network or device path")
    if re.fullmatch(r"[A-Za-z]:[\\/]*", raw) or raw in ("/", "\\"):
        raise ValueError(f"{label} is too broad")
    if (isinstance(value, Path) and value.is_absolute() and value.exists()) or (Path(raw).is_absolute() and Path(raw).exists()):
        path = Path(raw)
    else:
        path = _path_from_text(raw)
    if not path.is_absolute() or not path.exists() or not path.is_dir() or path.is_symlink():
        raise ValueError(f"{label} must be an existing absolute directory")
    resolved = path.resolve()
    if resolved == Path("/") or resolved == Path.home().resolve() or _is_mount(resolved) or re.fullmatch(r"/mnt/[A-Za-z]", str(resolved)) or _is_denied(resolved):
        raise ValueError(f"{label} is too broad or policy denied")
    return resolved


def _sensitive_path(path: Path | str) -> bool:
    return bool(_SECRET_PATH.search(str(path).replace("/", "\\")))


def _redacted(*, record_id: str | None, generation_id: str | None, reasons: tuple[str, ...], source: str, status: str = "policy_refused") -> QragHit:
    return QragHit(path="<policy-redacted>", record_id=record_id, generation_id=generation_id, match_reasons=reasons, stale_status=status, source=source)


def _verify(path_text: str, roots: tuple[Path, ...], query: str, *, record_id: str | None = None, generation_id: str | None = None, reasons: tuple[str, ...] = (), source: str = "qrag_historical") -> QragHit:
    raw_path = Path(path_text)
    if raw_path.is_absolute() and (raw_path.drive or not os.name == "nt"):
        candidate = raw_path
    else:
        candidate = _path_from_text(path_text)
        if not candidate.exists() and os.name == "nt":
            match = re.match(r"^/mnt/([A-Za-z])(?:/(.*))?$", str(candidate).replace("\\", "/"))
            if match:
                win_candidate = Path(f"{match.group(1).upper()}:/") / (match.group(2) or "")
                if win_candidate.exists():
                    candidate = win_candidate
    if _sensitive_path(candidate):
        return _redacted(record_id=record_id, generation_id=generation_id, reasons=reasons, source=source)
    try:
        if candidate.is_symlink():
            return QragHit(path=str(candidate), record_id=record_id, generation_id=generation_id, match_reasons=reasons, stale_status="symlink_refused", source=source)
        current = candidate.resolve(strict=True)
    except OSError:
        return QragHit(path=str(candidate), record_id=record_id, generation_id=generation_id, match_reasons=reasons, stale_status="missing", source=source)
    if _sensitive_path(current):
        return _redacted(record_id=record_id, generation_id=generation_id, reasons=reasons, source=source)
    if not any(_inside(current, root) for root in roots):
        return QragHit(path=str(current), record_id=record_id, generation_id=generation_id, match_reasons=reasons, stale_status="outside_allowed_root", source=source)
    try:
        if not stat.S_ISREG(current.stat().st_mode):
            raise OSError("not regular")
        if current.stat().st_size > FILE_BYTE_CAP:
            return QragHit(path=str(current), record_id=record_id, generation_id=generation_id, match_reasons=reasons, stale_status="oversized", source=source)
        raw = current.read_bytes()
    except OSError:
        return QragHit(path=str(current), record_id=record_id, generation_id=generation_id, match_reasons=reasons, stale_status="unreadable", source=source)
    if b"\x00" in raw:
        return QragHit(path=str(current), record_id=record_id, generation_id=generation_id, match_reasons=reasons, stale_status="binary_refused", source=source)
    text = raw.decode("utf-8", errors="replace")
    if _SENSITIVE_VALUE.search(text):
        return _redacted(record_id=record_id, generation_id=generation_id, reasons=reasons, source=source)
    terms = [term.lower() for term in re.findall(r"[A-Za-z0-9_]{2,}", query)]
    lines = text.splitlines()
    index = next((i for i, line in enumerate(lines) if not terms or all(term in line.lower() for term in terms)), None)
    info = current.stat()
    return QragHit(path=str(current), sha256=hashlib.sha256(raw).hexdigest(), byte_size=len(raw), mtime_ns=info.st_mtime_ns, line_start=index + 1 if index is not None else None, line_end=index + 1 if index is not None else None, excerpt=(lines[index] if index is not None else "")[:EXCERPT_CAP], record_id=record_id, generation_id=generation_id, match_reasons=reasons, source=source)


def _drive_root(search_root: Path) -> Path:
    match = re.match(r"^(/mnt/[A-Za-z])(?:/|$)", str(search_root))
    if match:
        return Path(match.group(1))
    return next((candidate for candidate in (search_root, *search_root.parents) if _is_mount(candidate)), Path(search_root.anchor))


def _manifest_locator(search_root: Path) -> tuple[Path, Path]:
    drive_root = _drive_root(search_root)
    return drive_root / ".MANIFEST.paths.txt", drive_root / ".MANIFEST.md"


def _manifest_generation(note: Path) -> str | None:
    try:
        with note.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                match = re.search(r"Generated:\*\*\s*(.+)", line)
                if match:
                    return match.group(1).strip()[:100]
    except OSError:
        return None
    return None


def _manifest_identity(path: Path) -> dict[str, Any]:
    try:
        info = path.stat()
    except OSError:
        return {"available": False}
    return {"available": True, "byte_size": info.st_size, "mtime_ns": info.st_mtime_ns}


def _path_matches_query(value: str, query: str, terms: list[str]) -> bool:
    # An explicit filename is not a bag of tokens: its extension must not
    # match every file beneath a parent such as "python_project".
    if re.fullmatch(r"[\w.-]+\.[A-Za-z0-9]+", query) and Path(query).suffix.lower() in _TEXT_EXTENSIONS:
        return value.replace("\\", "/").rsplit("/", 1)[-1].casefold() == query.casefold()
    return any(term in value.lower() for term in terms)


def _manifest_search(query: str, roots: tuple[Path, ...], search_root: Path) -> tuple[list[QragHit], list[QragHit], dict[str, Any], str | None]:
    started = time.monotonic()
    paths_file, note = _manifest_locator(search_root)
    bound: dict[str, Any] = {"manifest_path": str(paths_file), "manifest_note_path": str(note), "identity": _manifest_identity(paths_file), "rows_examined": 0, "row_cap": MANIFEST_ROW_CAP, "candidate_cap": MANIFEST_CANDIDATE_CAP, "candidate_count": 0, "outside_skipped": 0, "policy_skipped": 0, "time_cap_seconds": MANIFEST_TIME_CAP_SECONDS, "truncated": False}
    generation, hits, skipped = _manifest_generation(note), [], []
    if not paths_file.is_file():
        return hits, skipped, bound, generation
    terms = [term.lower() for term in re.findall(r"[A-Za-z0-9_]{2,}", query)]
    try:
        with paths_file.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if bound["rows_examined"] >= MANIFEST_ROW_CAP or time.monotonic() - started >= MANIFEST_TIME_CAP_SECONDS:
                    bound["truncated"] = True
                    break
                bound["rows_examined"] += 1
                value = line.strip()
                if not value:
                    continue
                path_match = _path_matches_query(value, query, terms)
                if not path_match:
                    continue
                raw_path = Path(value)
                if raw_path.is_absolute() and (raw_path.drive or not os.name == "nt"):
                    candidate = raw_path
                else:
                    candidate = _path_from_text(value)
                if _sensitive_path(candidate):
                    bound["policy_skipped"] += 1
                    continue
                canonical = Path(os.path.normpath(str(candidate)))
                if not canonical.is_absolute() or not any(_inside(canonical, root) for root in roots):
                    bound["outside_skipped"] += 1
                    continue
                if bound["candidate_count"] >= MANIFEST_CANDIDATE_CAP:
                    bound["truncated"] = True
                    break
                bound["candidate_count"] += 1
                hit = _verify(value, roots, query, generation_id=generation, reasons=(("manifest_path_match",) if path_match else ("manifest_content_match",)), source="manifest_current")
                if hit.stale_status is not None:
                    skipped.append(hit)
                elif path_match or not terms or all(term in hit.excerpt.lower() for term in terms):
                    hits.append(hit)
                    if len(hits) >= QRAG_LIMIT:
                        bound["truncated"] = True
                        break
    except OSError:
        bound["unavailable"] = True
    return hits, skipped, bound, generation


def _live_search(query: str, roots: tuple[Path, ...], search_root: Path) -> tuple[list[QragHit], dict[str, Any]]:
    started = time.monotonic()
    directories = files = bytes_read = 0
    truncated, found = False, []
    terms = [term.lower() for term in re.findall(r"[A-Za-z0-9_]{2,}", query)]
    for current, dirs, names in os.walk(search_root, followlinks=False):
        directories += 1
        dirs[:] = [name for name in dirs if name not in _GENERATED_DIR and not _sensitive_path(Path(current) / name)]
        if directories > LIVE_DIRECTORY_CAP or time.monotonic() - started >= LIVE_TIME_CAP_SECONDS:
            truncated = True
            break
        for name in names:
            if files >= LIVE_FILE_CAP or bytes_read >= LIVE_BYTE_CAP or time.monotonic() - started >= LIVE_TIME_CAP_SECONDS:
                truncated = True
                break
            candidate = Path(current) / name
            if candidate.is_symlink() or candidate.suffix.lower() not in _TEXT_EXTENSIONS or _sensitive_path(candidate):
                continue
            files += 1
            path_match = _path_matches_query(str(candidate), query, terms)
            hit = _verify(str(candidate), roots, query, reasons=(("live_path_match",) if path_match else ("live_content_match",)), source="live_current")
            bytes_read += int(hit.byte_size or 0)
            if hit.stale_status is None and (path_match or not terms or all(term in hit.excerpt.lower() for term in terms)):
                found.append(hit)
                if len(found) >= QRAG_LIMIT:
                    truncated = True
                    break
        if truncated:
            break
    return found, {"directories_examined": directories, "directory_cap": LIVE_DIRECTORY_CAP, "files_examined": files, "file_cap": LIVE_FILE_CAP, "bytes_read": bytes_read, "byte_cap": LIVE_BYTE_CAP, "time_cap_seconds": LIVE_TIME_CAP_SECONDS, "truncated": truncated}


def _remember(result: DiscoveryResult) -> DiscoveryResult:
    global _LAST_SUMMARY
    _LAST_SUMMARY = {"qrag": result.qrag_outcome, "qrag_ready": result.qrag_ready, "last_status": result.status, "truth": result.truth, "hit_count": len(result.hits), "skipped_count": len(result.skipped_hits), "elapsed_ms": result.elapsed_ms}
    return result


def status() -> dict[str, Any]:
    summary = dict(_LAST_SUMMARY)
    try:
        code, payload = _http_json("GET", READY_URL)
        summary["qrag_ready"] = code == 200 and payload.get("ready") is True
        summary["qrag"] = "ready" if summary["qrag_ready"] else "unavailable"
    except (OSError, ValueError, error.URLError):
        summary["qrag_ready"], summary["qrag"] = False, "unavailable"
    return summary


def discover(description: str, project_root: str | Path, approved_root: str | Path | None = None) -> DiscoveryResult:
    started = time.monotonic()
    query = description.strip() if isinstance(description, str) else ""
    if not query or len(query) > 1000:
        raise ValueError("description must be a non-empty string of at most 1000 characters")
    if _SENSITIVE_VALUE.search(query):
        return _remember(DiscoveryResult(query="<policy-redacted>", status="policy_refused", truth="NOT_CHECKED", source_chain=("policy",), skipped_reasons=("sensitive_query",), elapsed_ms=int((time.monotonic() - started) * 1000)))
    project, search_root = _root(project_root, "project_root"), None
    if approved_root is not None:
        approved = _root(approved_root, "approved_root")
        if not _inside(project, approved):
            raise ValueError("approved_root must be a safe ancestor of project_root")
        search_root = approved
    else:
        search_root = project
    roots = (search_root,)
    if re.fullmatch(r"[\w.-]+\.[A-Za-z0-9]+", query) and Path(query).suffix.lower() in _TEXT_EXTENSIONS:
        exact = _verify(str(project / query), roots, query,
                        reasons=("exact_project_filename",), source="live_current")
        if exact.stale_status is None:
            return _remember(DiscoveryResult(query=query, status="confirmed", truth="CONFIRMED",
                hits=(exact,), source_chain=("live_current",), live_search_root=str(project),
                live_search_bound={"mode": "exact_project_file_only", "files_examined": 1,
                                   "bytes_read": exact.byte_size, "complete": False},
                warnings=("Only the exact project file was checked; historical index not queried",),
                elapsed_ms=int((time.monotonic() - started) * 1000)))
    ready: bool | None = None
    outcome, qstatus, qtruth, qbound = "unavailable", None, None, {}
    chain, warnings, skipped, current_qrag = ["qrag_ready"], [], [], []
    try:
        ready_code, ready_payload = _http_json("GET", READY_URL)
        ready = ready_code == 200 and ready_payload.get("ready") is True
        if ready:
            chain.append("qrag_search")
            code, payload = _http_json("POST", SEARCH_URL, {"query": query, "mode": "deterministic_only", "format": "json", "limit": QRAG_LIMIT, "candidate_cap": CANDIDATE_CAP})
            qstatus = payload.get("status") if isinstance(payload.get("status"), str) else "MALFORMED"
            qtruth = payload.get("truth") if isinstance(payload.get("truth"), str) else None
            qbound = payload.get("bound") if isinstance(payload.get("bound"), dict) else {}
            response_hits = payload.get("hits")
            if code != 200:
                outcome = "unavailable"
            elif qstatus in {"POLICY_REDACTED", "SENSITIVE_QUERY_REFUSED"}:
                outcome = "policy_refused"
            elif qstatus in {"NO_SUFFICIENT_MATCH", "NO_MATCH"}:
                outcome = "no_match"
            elif qstatus != "OK" or qtruth != "INDEXED_HISTORICAL" or not isinstance(payload.get("bound"), dict) or not isinstance(response_hits, list):
                outcome = "malformed"
            elif not response_hits:
                outcome = "no_match"
            else:
                outcome = "ok"
                for item in response_hits[:QRAG_LIMIT]:
                    if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                        skipped.append(_redacted(record_id=None, generation_id=None, reasons=("malformed_qrag_hit",), source="qrag_historical", status="malformed"))
                        continue
                    reasons = tuple(value for value in item.get("match_reasons", []) if isinstance(value, str))
                    hit = _verify(item["path"], roots, query, record_id=str(item.get("record_id") or "") or None, generation_id=str(item.get("generation_id") or "") or None, reasons=reasons)
                    (current_qrag if hit.stale_status is None else skipped).append(hit)
        else:
            outcome = "unavailable"
    except (OSError, ValueError, error.URLError):
        warnings.append("qrag_unavailable")
    if current_qrag:
        return _remember(DiscoveryResult(query=query, status="confirmed", truth="CONFIRMED", hits=tuple(current_qrag), skipped_hits=tuple(skipped), source_chain=tuple(chain), qrag_ready=ready, qrag_outcome=outcome, qrag_status=qstatus, qrag_truth=qtruth, qrag_bound=qbound, elapsed_ms=int((time.monotonic() - started) * 1000)))
    manifest_hits, manifest_skipped, manifest_bound, generation = _manifest_search(query, roots, search_root)
    chain.append("manifest_current")
    skipped.extend(manifest_skipped)
    live_hits, live_bound = _live_search(query, roots, search_root)
    chain.append("live_current")
    seen = {hit.path for hit in manifest_hits}
    current = tuple(manifest_hits + [hit for hit in live_hits if hit.path not in seen])
    return _remember(DiscoveryResult(query=query, status="confirmed" if current else "not_checked", truth="CONFIRMED" if current else "NOT_CHECKED", hits=current, skipped_hits=tuple(skipped), source_chain=tuple(chain), qrag_ready=ready, qrag_outcome=outcome, qrag_status=qstatus, qrag_truth=qtruth, qrag_bound=qbound, manifest_generation=generation, manifest_bound=manifest_bound, live_search_root=str(search_root), live_search_bound=live_bound, warnings=tuple(warnings), elapsed_ms=int((time.monotonic() - started) * 1000)))
