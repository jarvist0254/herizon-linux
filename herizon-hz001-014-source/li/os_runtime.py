"""Bounded offline workflow using actual local reads and existing broker contracts."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import stat
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from li.capabilities.broker import CapabilityBroker
from li.heads.base import default_heads
from li.hz.plan import EffectClass
from li.hz.policy import Authority
from li.intent.planner import TargetIdentity
from li.intent.resolver import CapabilityRegistry, FileIntelligence, IndexRow, IntentRequest, Inventory, RegistryEntry, Resolution
from li.intent.shell import IntentShell, stable_id
from li.rag.index import Chunk, Index, tokenize

def packaged_version(path=Path(__file__).resolve().parents[1] / 'runtime-version.json'):
    try:
        value = json.loads(Path(path).read_text())['version']
        if isinstance(value, str) and re.fullmatch(r'[0-9][A-Za-z0-9.+~:-]*', value):
            return value
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return 'unpackaged-development'


VERSION = packaged_version()
MAX_FILE_BYTES = 262_144
MAX_FILES = 512
MAX_TOTAL_BYTES = 16_777_216
TEXT_EXTENSIONS = {".txt", ".md", ".rst", ".json", ".cfg", ".conf"}
SENSITIVE = {"secrets", "credentials", "passwords", "tokens"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = (json.dumps(value, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    if shutil.disk_usage(path.parent).free < len(data) + 65_536:
        raise OSError("Insufficient measured space for evidence")
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if temporary.exists():
            temporary.unlink()


def root_id(root: Path) -> str:
    return stable_id("root", root.as_posix().rstrip("/").lower())


def safe_read(root: Path, relative: str) -> tuple[bytes, TargetIdentity]:
    """On Linux, traverse directory descriptors with O_NOFOLLOW, including parents."""
    parts = relative.replace("\\", "/").split("/")
    if not parts or any(p in {"", ".", ".."} or p.startswith(".") for p in parts):
        raise PermissionError("Select a regular document within an approved root")
    if any(Path(p).stem.lower() in SENSITIVE for p in parts):
        raise PermissionError("Sensitive document excluded from the offline collection")
    path = root.joinpath(*parts)
    if path.suffix.lower() not in TEXT_EXTENSIONS:
        raise PermissionError("Document type is outside the selected text collection")
    handles = []
    try:
        if os.name == "posix":
            current = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            handles.append(current)
            for part in parts[:-1]:
                current = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
                handles.append(current)
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=current)
        else:
            cursor = root
            for part in parts:
                cursor /= part
                if cursor.is_symlink():
                    raise PermissionError("Symlink documents are excluded")
            path.resolve(strict=True).relative_to(root)
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        handles.append(fd)
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_FILE_BYTES:
            raise PermissionError("Document must be a regular file of at most 256 KiB")
        with os.fdopen(os.dup(fd), "rb") as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
        after = os.fstat(fd)
        current_stat = path.stat()
        if (before.st_ino, before.st_dev, before.st_size, before.st_mtime_ns) != (
            after.st_ino, after.st_dev, after.st_size, after.st_mtime_ns
        ) or (after.st_ino, after.st_dev) != (current_stat.st_ino, current_stat.st_dev):
            raise OSError("Document changed during observation")
        if path.resolve(strict=True) != path or len(data) > MAX_FILE_BYTES:
            raise PermissionError("Document path changed or exceeds the bound")
        data.decode("utf-8")
        if b"\x00" in data:
            raise ValueError("Binary data is outside the text collection")
        return data, TargetIdentity(target=path.as_posix(), exists=True,
            digest=hashlib.sha256(data).hexdigest(), size=len(data),
            mtime_ns=str(after.st_mtime_ns), readable=True, observed_via="local-descriptor-read")
    finally:
        for handle in reversed(handles):
            os.close(handle)


@dataclass
class Prepared:
    resolution: Resolution | None
    authority: Authority | None
    adapter: "ReadAdapter | None"
    reason: str = ""

    @property
    def executable(self) -> bool:
        return bool(self.resolution and self.resolution.plan and self.resolution.plan.executable)

    def public(self) -> dict:
        return {"state": "PREPARED" if self.executable else "REFUSED", "reason": self.reason,
                "plan": self.resolution.plan.to_public_dict() if self.resolution and self.resolution.plan else None,
                "fault": self.resolution.fault.to_public_dict() if self.resolution and self.resolution.fault else None,
                "execution_required": self.executable}


class ReadAdapter:
    """Production console inspection adapter; never launches a registered app."""
    def __init__(self, root: Path, state: Path):
        self.root, self.state, self.observed_text = root, state, ""

    def current_identity(self, target: str) -> TargetIdentity | None:
        try:
            return safe_read(self.root, Path(target).relative_to(self.root).as_posix())[1]
        except (OSError, ValueError):
            return None

    def authorize(self, request, action):
        if action.target.root_id != root_id(self.root):
            raise PermissionError("Root binding is not registered")
        _, identity = safe_read(self.root, action.target.document_ref)
        if (identity.digest, identity.size, identity.mtime_ns) != (
            action.precondition.sha256, action.precondition.bytes, action.precondition.mtime_ns
        ):
            raise PermissionError("Target changed since planning")

    def dispatch(self, action):
        journal_path = self.state / "journal" / (action.action_id + ".json")
        record = {"action_id": action.action_id, "task_id": action.task_id,
                  "target": action.target.document_ref, "phase": "dispatched", "state": "undetermined"}
        atomic_json(journal_path, record)  # durable outbox before actual read
        data, identity = safe_read(self.root, action.target.document_ref)
        if (identity.digest, identity.size, identity.mtime_ns) != (
            action.precondition.sha256, action.precondition.bytes, action.precondition.mtime_ns
        ):
            raise PermissionError("Target changed at dispatch; result is uncertain")
        self.observed_text = data.decode("utf-8")
        audit_path = self.state / "observations" / (action.action_id + ".json")
        atomic_json(audit_path, {"identity": identity.to_public_dict(), "text": self.observed_text,
                               "measured_at": now(), "action_id": action.action_id})
        record.update(phase="completed", state="observed", audit_ref=audit_path.as_posix())
        atomic_json(journal_path, record)
        return {"action_id": action.action_id, "task_id": action.task_id,
                "request_sha256": action.digest, "state": "observed"}, True

    def journal(self, action_id):
        path = self.state / "journal" / (action_id + ".json")
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


class OfflineRuntime:
    def __init__(self, roots: list[Path], state: Path):
        self.roots = tuple(dict.fromkeys(Path(p).resolve(strict=True) for p in roots))
        if any(not root.is_dir() for root in self.roots):
            raise ValueError("Every selected root must be a directory")
        self.state = Path(state).expanduser().resolve()
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.system_root = self.state / "system"
        self.system_root.mkdir(exist_ok=True, mode=0o700)
        self.refresh_system()

    def refresh_system(self):
        memory = {}
        if Path("/proc/meminfo").is_file():
            for line in Path("/proc/meminfo").read_text().splitlines():
                fields = line.split()
                if fields[0] in {"MemTotal:", "MemAvailable:"}:
                    memory[fields[0].rstrip(":")] = int(fields[1]) * 1024
        facts = {"measured_at": now(), "os": platform.system(), "kernel": platform.release(),
                 "architecture": platform.machine(), "python": platform.python_version(),
                 "disk_free_bytes": shutil.disk_usage(self.state).free,
                 "memory_bytes": memory, "hostname": platform.node()}
        atomic_json(self.system_root / "system-facts.json", facts)
        return facts

    def status(self):
        facts = self.refresh_system()
        return {"version": VERSION, "release_track": "developer", "system": facts,
                "resources": {"disk_free_bytes": facts["disk_free_bytes"], "memory_bytes": facts["memory_bytes"], "vram": "NOT_CHECKED"},
                "retrieval": {"mode": "local_BM25_current_reads", "selected_roots": [p.as_posix() for p in self.roots], "max_files": MAX_FILES},
                "heads": {"mode": "deterministic_reference", "reference_heads_instantiated": len(default_heads()), "trained_models_loaded": 0},
                "pyre": {"state": "NOT_CHECKED", "reason": "External PyRe scheduler is not activated; disk admission is measured locally."},
                "intent": {"mode": "broker_files.open_console_inspection", "network_required": False},
                "production_qualification": "NOT_CHECKED"}

    def documents(self):
        documents, total, seen = [], 0, set()
        for root in (*self.roots, self.system_root):
            for directory, names, files in os.walk(root, followlinks=False):
                names[:] = sorted(n for n in names if not n.startswith(".") and not Path(directory, n).is_symlink() and n.lower() not in SENSITIVE)
                for name in sorted(files):
                    path = Path(directory, name)
                    if path in seen:
                        continue
                    if path.suffix.lower() not in TEXT_EXTENSIONS or name.startswith(".") or path.is_symlink():
                        continue
                    relative = path.relative_to(root).as_posix()
                    try:
                        data, identity = safe_read(root, relative)
                    except (OSError, ValueError):
                        continue
                    seen.add(path)
                    total += len(data)
                    documents.append((root, relative, data, identity))
                    if len(documents) > MAX_FILES or total > MAX_TOTAL_BYTES:
                        raise ValueError("Selected collection exceeds 512 files or 16 MiB; select a narrower root")
        return documents

    def retrieve(self, query: str):
        from li.os_retrieval import query_variants, fused_search
        variants = query_variants(query)
        chunks, identities, roots = [], {}, {}
        for root, relative, data, identity in self.documents():
            path = root.joinpath(relative).as_posix()
            identities[path], roots[path] = identity, (root, relative)
            lines = data.decode("utf-8").splitlines()
            for start in range(0, len(lines), 45):
                chunks.append(Chunk(path, start + 1, min(start + 60, len(lines)), "\n".join(lines[start:start + 60])))
        terms, hits = set(term for variant in variants for term in tokenize(variant)), []
        for score, chunk in fused_search(chunks, variants, k=6):
            if not terms.intersection(tokenize(chunk.text)):
                continue
            try:
                current = safe_read(*roots[chunk.path])[1]
            except (OSError, ValueError):
                continue
            if current.digest != identities[chunk.path].digest:
                continue
            hits.append({"path": chunk.path, "start": chunk.start, "end": chunk.end,
                         "text": chunk.text, "sha256": current.digest, "score": score, "observed_at": now()})
        return {"state": "AVAILABLE" if hits else "INSUFFICIENT_EVIDENCE", "query": query,
                "answer_mode": "source_excerpts", "citations": hits,
                "retrieval": {"method": "original_first_bm25_rrf", "variants": variants},
                "message": "Current local evidence follows." if hits else "No current local evidence matched this question."}

    def prepare(self, query: str) -> Prepared:
        match = re.fullmatch(r"(?:read|open|show file|inspect)\s+(.+)", query.strip(), re.I)
        if not match or any(c in query for c in ";|&`\n\r$"):
            return Prepared(None, None, None, "Supported offline intents: inspect system, or read <exact selected document>.")
        target, choices = match[1].strip().strip('"'), []
        if target == (self.system_root / "system-facts.json").as_posix():
            choices = [(self.system_root, "system-facts.json")]
        elif query.strip().lower() == "inspect system":
            self.refresh_system()
            choices = [(self.system_root, "system-facts.json")]
        else:
            for root in self.roots:
                try:
                    candidate = Path(target)
                    relative = candidate.relative_to(root).as_posix() if candidate.is_absolute() else candidate.as_posix()
                    safe_read(root, relative)
                    choices.append((root, relative))
                except (OSError, ValueError):
                    continue
        if len(choices) != 1:
            return Prepared(None, None, None, "Select one exact, current document inside one approved root; absent or ambiguous targets are refused.")
        root, relative = choices[0]
        adapter = ReadAdapter(root, self.state)
        target_path = root.joinpath(relative).as_posix()
        identity = adapter.current_identity(target_path)
        if identity is None:
            return Prepared(None, None, None, "Document unavailable on current read.")
        task_id = "offline-" + uuid.uuid4().hex
        authority = Authority(authority_id="operator-" + task_id, task_id=task_id,
                              capabilities=frozenset({"files.open"}), allowed_roots=(root.as_posix(),),
                              purpose="Explicit console document inspection", standing_policy=True, limit_effects=1)
        registry = CapabilityRegistry((RegistryEntry(capability="files.open", version="1", aliases=("read", "open", "inspect"),
            effect=EffectClass.READ, observation_checks=("target.exists", "target.readable", "target.digest"),
            summary="Read current bytes into the local console observation record."),))
        request = IntentRequest(request_id="req-" + task_id, objective="read " + target_path, task_id=task_id)
        inventory = Inventory(files=FileIntelligence(
            rows=(IndexRow(target=target_path, terms=tuple(tokenize(target_path)), digest=identity.digest, observed_at=now()),),
            roots=(root.as_posix(),), identity_of=adapter.current_identity))
        resolution = IntentShell(task_id=task_id, offline=True, ai_enabled=False).resolve(request, registry, inventory, authority)
        return Prepared(resolution, authority, adapter, "Typed console read; no application launch or arbitrary command.")

    def execute(self, prepared: Prepared):
        if not prepared.executable:
            return prepared.public()
        result = IntentShell(task_id=prepared.authority.task_id, offline=True, ai_enabled=False).execute(
            prepared.resolution.plan,
            CapabilityBroker(action_authorizer=prepared.adapter.authorize, action_dispatcher=prepared.adapter.dispatch, offline=True),
            prepared.authority, prepared.adapter, now)
        public = result.to_public_dict()
        verified = bool(public["receipts"]) and all(r["verification"] == "PASS" and r["effect_state"] == "observed" for r in public["receipts"])
        payload = {"state": "VERIFIED" if verified else "UNVERIFIED", "execution": public,
                   "observed_text": prepared.adapter.observed_text if verified else "",
                   "provenance": "local observation; not a cryptographic signature or executable certification"}
        receipt_path = self.state / "receipts" / (prepared.authority.task_id + ".json")
        payload["receipt_path"] = receipt_path.as_posix()
        atomic_json(receipt_path, payload)
        return payload


def selftest(state: Path) -> dict:
    """Shipped behavioral acceptance; failure cannot return success."""
    state.mkdir(parents=True, exist_ok=True)
    checks = []
    with tempfile.TemporaryDirectory(prefix="selftest-", dir=state) as temporary:
        base = Path(temporary)
        root = base / "documents"
        root.mkdir()
        document = root / "guide.txt"
        document.write_text("Offline recovery uses original boot media.\n", encoding="utf-8")
        runtime = OfflineRuntime([root], base / "state")

        def check(name, operation):
            try:
                if not operation():
                    raise AssertionError("Required behavior was not observed")
                checks.append({"name": name, "state": "PASS"})
            except Exception as exc:
                checks.append({"name": name, "state": "FAIL", "reason": str(exc)})

        check("grounded local retrieval", lambda: bool(runtime.retrieve("recovery boot")["citations"]))
        prepared = runtime.prepare("read guide.txt")
        check("preview does not dispatch", lambda: prepared.executable and not list((runtime.state / "journal").glob("*.json")))
        check("broker receipt and observation", lambda: runtime.execute(prepared)["state"] == "VERIFIED")
        check("unknown intent refusal", lambda: not runtime.prepare("invent nonexistent capability").executable)
        check("root traversal refusal", lambda: not runtime.prepare("read ../guide.txt").executable)
        stale = runtime.prepare("read guide.txt")
        document.write_text("changed evidence\n", encoding="utf-8")
        check("changed plan target refusal", lambda: runtime.execute(stale)["state"] != "VERIFIED")
        check("stale retrieval exclusion", lambda: not runtime.retrieve("recovery boot")["citations"])
        check("measured system inspection", lambda: runtime.execute(runtime.prepare("inspect system"))["state"] == "VERIFIED")
        check("truthful model status", lambda: runtime.status()["heads"]["trained_models_loaded"] == 0)
        overlap_parent = base / "overlap"
        overlap_child = overlap_parent / "documents"
        overlap_child.mkdir(parents=True)
        (overlap_child / "guide.txt").write_text("Buckwheat document evidence.\n", encoding="utf-8")
        overlapping = OfflineRuntime([overlap_parent, overlap_child], base / "overlap-state")
        check("overlapping roots produce one source snapshot", lambda: len(overlapping.retrieve("buckwheat")["citations"]) == 1)
        if os.name == "posix":
            outside = base / "outside.txt"
            outside.write_text("outside secret saffron\n")
            (root / "link.txt").symlink_to(outside)
            check("symlink exclusion", lambda: not runtime.prepare("read link.txt").executable and not runtime.retrieve("saffron")["citations"])
    passed = sum(item["state"] == "PASS" for item in checks)
    return {"state": "PASS" if passed == len(checks) else "FAIL", "passed": passed, "total": len(checks), "checks": checks}
