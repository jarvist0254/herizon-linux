"""No-shell, bounded file operations limited to explicit approved roots."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree
import ctypes, difflib, hashlib, io, json, os, re, tempfile, uuid, zipfile
from li.projects import is_windows_protected_or_broad


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read("word/document.xml")
    root = ElementTree.fromstring(xml)
    parts = [node.text for node in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t") if node.text]
    return "\n".join(parts)


def _pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception:
        chunks = re.findall(rb"\((?:\\.|[^\\)]){2,}\)", data)
        parts = []
        for raw in chunks:
            piece = raw[1:-1].decode("latin-1", "ignore")
            piece = piece.replace("\\n", "\n").replace("\\r", " ").replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\")
            if sum(ch.isalpha() for ch in piece) >= 3:
                parts.append(piece)
        return " ".join(parts)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _is_mount_supported(path: Path) -> bool:
    try:
        return path.is_mount()
    except NotImplementedError:
        return False


class DesktopUnavailable(ValueError):
    """The platform has no trusted Known-Folder Desktop result."""


def windows_desktop_from_wsl(*, users_root: Path | None = None) -> Path:
    """Map the Windows Desktop through the WSL drive mount.

    Does not read USERPROFILE, HOME, or Desktop env aliases. Uses the WSL
    username against /mnt/c/Users/<name>/Desktop, matching the token-path
    convention in li.power.
    """
    users = Path(users_root) if users_root is not None else Path("/mnt/c/Users")
    if not users.is_dir():
        raise DesktopUnavailable("Desktop scope is unavailable on this host")
    name = Path.home().name
    if not name or name in {".", ".."} or any(separator in name for separator in "/\\"):
        raise DesktopUnavailable("Desktop known folder unavailable")
    candidate = users / name / "Desktop"
    if candidate.is_dir():
        return candidate
    raise DesktopUnavailable("Desktop known folder unavailable")


class KnownFolderDesktop:
    """Injectable Windows Known Folder adapter; never derives Desktop from env."""
    def desktop(self) -> Path:
        if os.name == "nt":
            return self._windows_known_folder()
        return windows_desktop_from_wsl()

    def _windows_known_folder(self) -> Path:
        class GUID(ctypes.Structure):
            _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                        ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]
        guid = GUID(0xB4BFCC3A, 0xDB2C, 0x424C,
                    (ctypes.c_ubyte * 8)(0xB0, 0x29, 0x7F, 0xE9, 0x9A, 0x87, 0xC6, 0x41))
        result = ctypes.c_wchar_p()
        code = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(result))
        if code != 0 or not result.value: raise DesktopUnavailable("Desktop known folder unavailable")
        try: return Path(result.value)
        finally: ctypes.windll.ole32.CoTaskMemFree(result)


@dataclass(frozen=True)
class Receipt:
    operation: str; path: str; before_hash: str | None; after_hash: str | None; bytes: int
    timestamp: str; receipt_id: str; checkpoint_id: str | None = None; diff: str = ""
    tree_count: int = 0; truth: str = "CONFIRMED"; truncated: bool = False; omitted: int = 0


@dataclass(frozen=True)
class FindResult:
    truth: str; hits: tuple[dict, ...]; files_searched: int; truncated: bool
    scope: tuple[str, ...] = (); candidates: int = 0; omitted: int = 0; visited: int = 0


@dataclass(frozen=True)
class ReadResult:
    truth: str; path: str; content: str; bytes: int; mtime: float
    truncated: bool; kind: str; reason: str = ""


class FileOperationService:
    MAX_CONTENT_BYTES = 1_000_000
    MAX_DIFF_CHARS = 4_000
    MAX_FIND_FILES = 100
    MAX_AUDIT_ENTRIES = 1_000
    MAX_READ_CHARS = 12_000

    def __init__(self, approved_roots, *, state_root: str | Path, desktop_adapter=None):
        self.roots = tuple(self._validate_root(Path(p)) for p in approved_roots)
        if not self.roots: raise ValueError("approved root required")
        self.state_root = Path(state_root).resolve()
        if any(_inside(self.state_root, root) or _inside(root, self.state_root) for root in self.roots):
            raise ValueError("state root must not overlap an approved root")
        self.desktop_adapter = desktop_adapter or KnownFolderDesktop()
        self.state_root.mkdir(parents=True, exist_ok=True)
        self.checkpoints = self.state_root / "checkpoints"; self.checkpoints.mkdir(exist_ok=True)
        self.audit_path = self.state_root / "file_operations.jsonl"

    @staticmethod
    def _protected(path: Path) -> bool:
        bad = {".git", ".ssh", ".env"}; hints = ("secret", "token", "password", "credential", "private", "apikey", "api_key", "key", "cert")
        return any(part.lower() in bad or any(hint in part.lower() for hint in hints) for part in path.parts)

    def _validate_root(self, raw: Path) -> Path:
        if is_windows_protected_or_broad(raw): raise ValueError("approved root is protected or too broad")
        cursor = Path(raw.anchor) if raw.is_absolute() else Path()
        for part in raw.parts[1 if raw.is_absolute() else 0:]:
            cursor /= part
            if cursor.is_symlink(): raise ValueError("approved root contains a symlink")
        if raw.is_symlink() or not raw.exists() or not raw.is_dir(): raise ValueError("approved root must be an existing directory")
        path = raw.resolve()
        if is_windows_protected_or_broad(path): raise ValueError("approved root is protected or too broad")
        if path == Path("/") or path == Path.home().resolve() or _is_mount_supported(path) or self._protected(path): raise ValueError("approved root is too broad")
        return path

    def _desktop_root(self) -> Path:
        raw = Path(self.desktop_adapter.desktop())
        try:
            resolved = raw.resolve()
        except OSError as exc:
            raise DesktopUnavailable("Desktop known folder unavailable") from exc
        root = self._validate_root(resolved)
        if _inside(self.state_root, root) or _inside(root, self.state_root): raise ValueError("Desktop overlaps state root")
        return root

    def _path(self, value: str, *, exists: bool = False, desktop: bool = False) -> Path:
        if not isinstance(value, str) or not value or "\x00" in value or any(x in value for x in ("*", "?", "[")):
            raise ValueError("unsafe path")
        roots = (self._desktop_root(),) if desktop else self.roots
        raw = Path(value); candidate = roots[0] / raw if not raw.is_absolute() else raw
        try: resolved = candidate.resolve(strict=exists)
        except OSError as exc: raise ValueError("path cannot be resolved") from exc
        if not any(_inside(resolved, root) for root in roots) or self._protected(resolved): raise ValueError("path outside approved scope")
        return resolved

    def _checked_data(self, value: str) -> bytes:
        if not isinstance(value, str): raise ValueError("content must be text")
        data = value.encode("utf-8")
        if len(data) > self.MAX_CONTENT_BYTES: raise ValueError("content exceeds bound")
        return data

    def _write_atomic(self, path: Path, data: bytes, *, replace: bool, roots=None) -> None:
        if len(data) > self.MAX_CONTENT_BYTES: raise ValueError("content exceeds bound")
        parent = path.parent.resolve()
        allowed = self.roots if roots is None else roots
        if not any(_inside(parent, root) for root in allowed): raise ValueError("parent outside approved scope")
        parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix=".file-operation-", dir=parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data); stream.flush(); os.fsync(stream.fileno())
            if replace: self._replace(temp, path)
            else: os.link(temp, path); os.unlink(temp)
        finally:
            if os.path.exists(temp): os.unlink(temp)

    def _replace(self, source, target): os.replace(source, target)

    def _write_checkpoint(self, path: Path, data: bytes) -> None:
        fd, temp = tempfile.mkstemp(prefix=".checkpoint-", dir=self.checkpoints)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data); stream.flush(); os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            if os.path.exists(temp): os.unlink(temp)

    def _checkpoint(self, target: Path, content: bytes) -> str:
        target_hash, content_hash = _sha(str(target).encode()), _sha(content)
        checkpoint_id = _sha(b"file-operation-checkpoint-v1\0" + target_hash.encode() + b"\0" + content_hash.encode())
        data = self.checkpoints / (checkpoint_id + ".bin"); meta = self.checkpoints / (checkpoint_id + ".json")
        self._write_checkpoint(data, content)
        try: self._write_checkpoint(meta, json.dumps({"version": 1, "checkpoint_id": checkpoint_id, "target_hash": target_hash, "content_hash": content_hash}, sort_keys=True).encode())
        except BaseException:
            data.unlink(missing_ok=True); raise
        return checkpoint_id

    def _receipt(self, operation, path, before, after, checkpoint=None, diff="", *, tree_count=0, truth="CONFIRMED", truncated=False, omitted=0):
        receipt = Receipt(operation, str(path), before, after, path.stat().st_size if path.is_file() else 0, _now(), uuid.uuid4().hex, checkpoint, diff[:self.MAX_DIFF_CHARS], tree_count, truth, truncated, omitted)
        logged = {"operation": operation, "before_hash": before, "after_hash": after, "bytes": receipt.bytes, "timestamp": receipt.timestamp, "receipt_id": receipt.receipt_id, "checkpoint_id": checkpoint, "tree_count": tree_count, "truth": truth, "truncated": truncated, "omitted": omitted}
        with self.audit_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(logged, separators=(",", ":")) + "\n"); stream.flush(); os.fsync(stream.fileno())
        return receipt

    def create(self, path: str, content: str, *, desktop: bool = False) -> Receipt:
        data = self._checked_data(content); target = self._path(path, desktop=desktop)
        if target.exists(): raise FileExistsError("target exists")
        roots = (self._desktop_root(),) if desktop else self.roots
        self._write_atomic(target, data, replace=False, roots=roots)
        return self._receipt("create", target, None, _sha(data))

    def amend(self, path: str, old: str, new: str, *, expected_hash: str | None = None, desktop: bool = False) -> Receipt:
        target = self._path(path, exists=True, desktop=desktop)
        if target.stat().st_size > self.MAX_CONTENT_BYTES: raise ValueError("binary or oversized file")
        before = target.read_bytes()
        if b"\0" in before: raise ValueError("binary or oversized file")
        before_hash = _sha(before)
        if expected_hash is not None and (not isinstance(expected_hash, str) or expected_hash != before_hash): raise ValueError("hash guard refused")
        if not isinstance(old, str) or not isinstance(new, str): raise ValueError("amend values must be text")
        text = before.decode("utf-8")
        if old == new or text.count(old) != 1: raise ValueError("old must occur exactly once and change content")
        after = self._checked_data(text.replace(old, new)); checkpoint = self._checkpoint(target, before)
        roots = (self._desktop_root(),) if desktop else self.roots
        self._write_atomic(target, after, replace=True, roots=roots)
        diff = "".join(difflib.unified_diff(text.splitlines(True), after.decode("utf-8").splitlines(True), fromfile="before", tofile="after"))
        return self._receipt("amend", target, before_hash, _sha(after), checkpoint, diff)

    def restore(self, path: str, checkpoint_id: str, *, expected_hash: str, desktop: bool = False) -> Receipt:
        target = self._path(path, exists=True, desktop=desktop)
        if not isinstance(checkpoint_id, str) or len(checkpoint_id) != 64 or any(c not in "0123456789abcdef" for c in checkpoint_id): raise ValueError("invalid checkpoint")
        meta, cp = self.checkpoints / (checkpoint_id + ".json"), self.checkpoints / (checkpoint_id + ".bin")
        if not meta.is_file() or not cp.is_file(): raise FileNotFoundError("checkpoint not found")
        try: bound = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError) as exc: raise ValueError("invalid checkpoint") from exc
        if bound.get("version") != 1 or bound.get("checkpoint_id") != checkpoint_id or bound.get("target_hash") != _sha(str(target).encode()): raise ValueError("invalid checkpoint")
        before = target.read_bytes(); before_hash = _sha(before)
        if not isinstance(expected_hash, str) or before_hash != expected_hash: raise ValueError("hash guard refused")
        if cp.stat().st_size > self.MAX_CONTENT_BYTES: raise ValueError("invalid checkpoint")
        after = cp.read_bytes()
        if bound.get("content_hash") != _sha(after) or checkpoint_id != _sha(b"file-operation-checkpoint-v1\0" + bound["target_hash"].encode() + b"\0" + bound["content_hash"].encode()): raise ValueError("invalid checkpoint")
        roots = (self._desktop_root(),) if desktop else self.roots
        self._write_atomic(target, after, replace=True, roots=roots)
        diff = "".join(difflib.unified_diff(before.decode("utf-8", "replace").splitlines(True), after.decode("utf-8", "replace").splitlines(True), fromfile="before", tofile="after"))
        return self._receipt("restore", target, before_hash, _sha(after), checkpoint_id, diff)

    def find(self, query: str, *, max_files: int = 100, desktop: bool = False) -> FindResult:
        if not isinstance(query, str) or not query or not isinstance(max_files, int) or isinstance(max_files, bool) or not 1 <= max_files <= self.MAX_FIND_FILES: raise ValueError("invalid find request")
        if desktop:
            return self._find_desktop(query, max_files=max_files)
        hits=[]; searched=0; visited=0; omitted=0; truncated=False
        roots = self.roots
        for root in roots:
            for base, dirs, names in os.walk(root, followlinks=False):
                safe_dirs=[]
                for name in dirs:
                    if visited >= max_files:
                        truncated=True; break
                    visited += 1
                    directory = Path(base) / name
                    if self._protected(directory) or directory.is_symlink(): omitted += 1
                    else: safe_dirs.append(name)
                dirs[:] = safe_dirs
                if truncated: break
                for name in names:
                    candidate = Path(base) / name
                    if visited >= max_files: truncated=True; break
                    visited += 1
                    if self._protected(candidate) or candidate.is_symlink(): omitted += 1; continue
                    if query.lower() not in str(candidate).lower(): continue
                    try:
                        stat = candidate.stat()
                        if stat.st_size > self.MAX_CONTENT_BYTES: omitted += 1; continue
                        data = candidate.read_bytes()
                    except OSError: omitted += 1; continue
                    searched += 1
                    if len(data) <= self.MAX_CONTENT_BYTES and b"\0" not in data:
                        hits.append({"path": str(candidate), "sha256": _sha(data), "bytes": len(data), "mtime": stat.st_mtime})
                if truncated: break
            if truncated: break
        return FindResult("CONFIRMED" if hits else "NOT_CHECKED" if truncated else "NO_MATCH", tuple(hits), searched, truncated, tuple(map(str, roots)), visited, omitted, visited)

    def _desktop_file_hit(self, candidate: Path) -> dict | None:
        try:
            stat = candidate.stat()
        except OSError:
            return None
        hit = {"path": str(candidate), "bytes": stat.st_size, "mtime": stat.st_mtime}
        if stat.st_size > self.MAX_CONTENT_BYTES:
            return hit
        try:
            data = candidate.read_bytes()
        except OSError:
            return hit
        if b"\0" not in data:
            hit["sha256"] = _sha(data)
            hit["bytes"] = len(data)
        return hit

    def _find_desktop(self, query: str, *, max_files: int) -> FindResult:
        """Name-first Desktop search so PDFs and Resume folders are not starved by decoy trees."""
        needle = query.lower()
        root = self._desktop_root()
        hits: list[dict] = []
        searched = visited = omitted = 0
        truncated = False
        visit_cap = max(max_files * 20, 400)

        def add_file(candidate: Path) -> None:
            nonlocal searched, visited, omitted, truncated
            if len(hits) >= max_files or visited >= visit_cap:
                truncated = True
                return
            visited += 1
            if self._protected(candidate) or candidate.is_symlink():
                omitted += 1
                return
            if needle not in str(candidate).lower():
                return
            hit = self._desktop_file_hit(candidate)
            if hit is None:
                omitted += 1
                return
            hit["root_id"] = "known-folder:desktop"
            hit["document_ref"] = candidate.relative_to(root).as_posix()
            searched += 1
            hits.append(hit)

        try:
            entries = list(os.scandir(root))
        except OSError as exc:
            raise ValueError("file operation unavailable") from exc
        files: list[Path] = []
        matching_dirs: list[Path] = []
        for entry in entries:
            path = Path(entry.path)
            try:
                is_symlink = entry.is_symlink()
                is_dir = entry.is_dir(follow_symlinks=False)
                is_file = entry.is_file(follow_symlinks=False)
            except OSError:
                omitted += 1
                continue
            if is_symlink or self._protected(path):
                omitted += 1
                continue
            if is_file:
                files.append(path)
            elif is_dir and needle in entry.name.lower():
                matching_dirs.append(path)
        for path in files:
            if truncated or len(hits) >= max_files:
                truncated = True
                break
            add_file(path)
        for directory in matching_dirs:
            if truncated or len(hits) >= max_files:
                truncated = True
                break
            visited += 1
            if visited >= visit_cap:
                truncated = True
                break
            for base, dirs, names in os.walk(directory, followlinks=False):
                safe_dirs = []
                for name in dirs:
                    if truncated or len(hits) >= max_files or visited >= visit_cap:
                        truncated = True
                        break
                    visited += 1
                    nested = Path(base) / name
                    if self._protected(nested) or nested.is_symlink():
                        omitted += 1
                    else:
                        safe_dirs.append(name)
                dirs[:] = safe_dirs
                if truncated:
                    break
                for name in names:
                    if truncated or len(hits) >= max_files or visited >= visit_cap:
                        truncated = True
                        break
                    add_file(Path(base) / name)
                if truncated:
                    break
        return FindResult("CONFIRMED" if hits else "NOT_CHECKED" if truncated else "NO_MATCH",
                          tuple(hits), searched, truncated, (str(root),), visited, omitted, visited)

    def read(self, path: str, *, desktop: bool = False, max_chars: int = 8_000) -> ReadResult:
        if not isinstance(max_chars, int) or isinstance(max_chars, bool) or not 128 <= max_chars <= self.MAX_READ_CHARS:
            raise ValueError("invalid read request")
        target = self._path(path, exists=True, desktop=desktop)
        if not target.is_file():
            raise FileNotFoundError("file or checkpoint not found")
        try:
            stat = target.stat()
        except OSError as exc:
            raise ValueError("file operation unavailable") from exc
        if stat.st_size > self.MAX_CONTENT_BYTES:
            return ReadResult("NOT_CHECKED", str(target), "", stat.st_size, stat.st_mtime, False, "oversized",
                              "file exceeds the read bound")
        try:
            data = target.read_bytes()
        except OSError as exc:
            raise ValueError("file operation unavailable") from exc
        suffix = target.suffix.lower()
        text, kind, reason = "", "text", ""
        if suffix == ".docx":
            try:
                text, kind = _docx_text(data), "docx"
            except Exception as exc:
                return ReadResult("NOT_CHECKED", str(target), "", stat.st_size, stat.st_mtime, False, "docx",
                                  f"docx extract failed: {type(exc).__name__}")
        elif suffix == ".pdf":
            text, kind = _pdf_text(data), "pdf"
            if not text.strip():
                return ReadResult("NOT_CHECKED", str(target), "", stat.st_size, stat.st_mtime, False, "pdf",
                                  "no extractable PDF text")
        elif b"\0" in data:
            return ReadResult("NOT_CHECKED", str(target), "", stat.st_size, stat.st_mtime, False, "binary",
                              "binary file")
        else:
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                text = data.decode("cp1252", "replace")
        truncated = len(text) > max_chars
        excerpt = text[:max_chars]
        if not excerpt.strip():
            return ReadResult("NOT_CHECKED", str(target), "", stat.st_size, stat.st_mtime, truncated, kind,
                              reason or "empty file")
        return ReadResult("CONFIRMED", str(target), excerpt, stat.st_size, stat.st_mtime, truncated, kind, reason)

    def _tree(self, target: Path) -> tuple[str, int, bool, int]:
        if target.is_file():
            try:
                if target.stat().st_size > self.MAX_CONTENT_BYTES: return _sha(b"oversized"), 1, True, 1
                data = target.read_bytes()
            except OSError:
                return _sha(b"read-error"), 1, True, 1
            return _sha(data), 1, False, 0
        rows=[]; count=0; omitted=0
        for base, dirs, names in os.walk(target, followlinks=False):
            safe_dirs=[]
            for name in dirs:
                directory = Path(base) / name
                if count >= self.MAX_AUDIT_ENTRIES: return _sha("\n".join(rows).encode()), count, True, omitted
                count += 1
                if directory.is_symlink() or self._protected(directory): omitted += 1
                else: safe_dirs.append(name)
            dirs[:] = safe_dirs
            for name in names:
                file = Path(base) / name
                if count >= self.MAX_AUDIT_ENTRIES: return _sha("\n".join(rows).encode()), count, True, omitted
                count += 1
                if file.is_symlink() or self._protected(file): omitted += 1; continue
                try:
                    stat=file.stat()
                    if stat.st_size > self.MAX_CONTENT_BYTES: omitted += 1; continue
                    rows.append(f"{file.relative_to(target)}:{_sha(file.read_bytes())}")
                except OSError: omitted += 1
        return _sha("\n".join(rows).encode()), count, bool(omitted), omitted

    def audit(self, path: str, *, desktop: bool = False) -> Receipt:
        target = self._path(path, exists=True, desktop=desktop)
        try: before, count, truncated, omitted = self._tree(target); after, post_count, post_truncated, post_omitted = self._tree(target)
        except OSError as exc: raise ValueError("audit unavailable") from exc
        return self._receipt("audit", target, before, after, tree_count=max(count, post_count), truth="NOT_CHECKED" if truncated or post_truncated else "CONFIRMED", truncated=truncated or post_truncated, omitted=omitted + post_omitted)
