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
from li.os_assistance_preferences import private_directory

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

#: After a ceiling is reached the walk keeps COUNTING candidates (never reading
#: them, since the bound exists to hold bytes) so the caller learns how much was
#: left out. Counting is itself capped: past this many further candidates the
#: omission total is reported as unknown-with-a-lower-bound instead of a number
#: nobody measured.
DISCOVERY_BOUND_FILES = MAX_FILES

TEXT_EXTENSIONS = {".txt", ".md", ".rst", ".json", ".cfg", ".conf"}
SENSITIVE = {"secrets", "credentials", "passwords", "tokens"}

#: An offline observation is this runtime's own evidence, not an Assistance effect
#: receipt, so it is written below a private sibling namespace. Sharing the Assistance
#: `state/receipts/` directory made that store fail closed over these five-field
#: records, refusing every confirmation in the same state directory.
RUNTIME_RECEIPTS_DIRECTORY = "runtime-receipts"
OFFLINE_PROVENANCE = "local observation; not a cryptographic signature or executable certification"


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


def _omission_phrase(coverage: dict) -> str:
    """Disclose bound exclusions, read failures and incomplete discovery separately."""
    omitted = coverage["files_omitted"]
    unreadable = coverage.get("files_unreadable", 0)
    walk_errors = coverage.get("os_walk_errors", 0)
    if omitted is None:
        text = (f"at least {coverage['files_omitted_at_least']} candidate files were not read "
                f"and the total could not be measured within the bound")
    elif omitted:
        text = f"{omitted} candidate files were not read because of collection bounds"
    elif unreadable:
        text = ""
    elif walk_errors:
        text = "no known candidate file was excluded by bounds"
    else:
        return "no candidate file was left unread"
    if unreadable:
        text += ("; " if text else "") + f"{unreadable} candidate files could not be read"
    if walk_errors:
        text += f"; {walk_errors} directory walk errors prevented complete discovery"
    return text


def _validation_phrase(coverage: dict, returned: int) -> str:
    """Disclose matches lost while re-reading the current files, separately from the walk.

    A candidate dropped at validation is a different measurement from a file the
    walk never reached: the disk scan can be COMPLETE while the answer is still
    partial. Borrowing the corpus-truncation wording for it would say the root
    holds unread material when it does not, and leaving it unmentioned would let
    a short list of otherwise-valid citations read as the whole answer. So this
    states its own count, its own reasons, and the scan's own result.
    """
    dropped = coverage["retrieval_evidence_dropped"]
    reasons = []
    if coverage["retrieval_dropped_changed_since_index"]:
        reasons.append(f"{coverage['retrieval_dropped_changed_since_index']} changed since indexing")
    if coverage["retrieval_dropped_unreadable"]:
        reasons.append(f"{coverage['retrieval_dropped_unreadable']} became unreadable")
    retained = (f"{returned} current citation(s) are returned, so the evidence you are given "
                f"is partial: matched candidates that failed validation are omitted"
                if returned else
                "No matched candidate survived validation, so no citation is returned; this "
                "is not evidence of absence")
    scan = ("The disk scan of the selected roots completed; this is a gap in re-validating "
            "retrieved candidates, not unread material in the corpus"
            if coverage["scan_complete"] else
            "This validation gap is separate from the PARTIAL corpus scan described above")
    return (f"Retrieval validation is PARTIAL: {dropped} of {returned + dropped} ranked "
            f"match(es) were dropped when the current file was re-read ({'; '.join(reasons)}); "
            f"{retained}. {scan}.")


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
        from li.os_retrieval import CANDIDATES_PER_VARIANT, MAX_VARIANTS, TOP_K
        facts = self.refresh_system()
        return {"version": VERSION, "release_track": "beta", "system": facts,
                "resources": {"disk_free_bytes": facts["disk_free_bytes"], "memory_bytes": facts["memory_bytes"], "vram": "NOT_CHECKED"},
                "retrieval": {"mode": "local_BM25_current_reads", "selected_roots": [p.as_posix() for p in self.roots],
                              "max_files": MAX_FILES, "max_total_bytes": MAX_TOTAL_BYTES,
                              "max_file_bytes": MAX_FILE_BYTES,
                              # These are memory-safety limits on what the caller
                              # selected, measured here, restated here: not a
                              # system-wide index and not a promise that anything
                              # outside the selected roots was looked at. The
                              # native backend supersedes this seam; until then
                              # the bounds stay and what they omit gets disclosed.
                              "bound_scope": "selected_roots", "seam": "legacy_bounded_runtime",
                              "system_wide_completeness_guaranteed": False,
                              "result_top_k": TOP_K, "candidates_per_variant": CANDIDATES_PER_VARIANT,
                              "variant_limit": MAX_VARIANTS},
                "heads": {"mode": "deterministic_reference", "reference_heads_instantiated": len(default_heads()), "trained_models_loaded": 0},
                "pyre": {"state": "NOT_CHECKED", "reason": "External PyRe scheduler is not activated; disk admission is measured locally."},
                "intent": {"mode": "broker_files.open_console_inspection", "network_required": False},
                "production_qualification": "NOT_CHECKED"}

    def collection(self, *, max_files=None, max_total_bytes=None, discovery_bound=None):
        """Return `(rows, coverage)`: the bounded snapshot and what the bound cost.

        This is where the old behavior was wrong in three ways at once. It walked
        the generated system-facts record as if it were user evidence and counted
        its bytes against the very bound it could blow, so a caller who selected
        exactly 512 documents was refused everything; and when a ceiling was
        reached it RAISED, which turns "this root is large" into "there is
        nothing here". A ceiling is a memory-safety limit for this legacy runtime
        -- 512 files / 16 MiB / 256 KiB per file for the user documents that were
        selected -- and hitting one is a reportable measurement, not an error.

        The numbers below are counted, not estimated. `documents()` kept its
        shape so callers that only wanted rows are unaffected.
        """
        max_files = MAX_FILES if max_files is None else max_files
        max_total_bytes = MAX_TOTAL_BYTES if max_total_bytes is None else max_total_bytes
        discovery_bound = (DISCOVERY_BOUND_FILES if discovery_bound is None
                           else discovery_bound)

        documents, total, seen = [], 0, set()
        scanned = candidates = duplicates = unreadable = omitted = 0
        walk_errors = 0
        stopped_by = None
        discovery_complete = True

        def note_walk_error(error):
            # os.walk swallows a directory read error by default and simply does
            # not yield it. That silently turns "this directory could not be read"
            # into "nothing here", which is the false-absence failure. Count it so
            # the scan can never be reported as complete over an unseen subtree.
            nonlocal walk_errors
            walk_errors += 1

        for root in self.roots:
            if not discovery_complete:
                break
            for directory, names, files in os.walk(root, followlinks=False, onerror=note_walk_error):
                names[:] = sorted(n for n in names if not n.startswith(".") and not Path(directory, n).is_symlink() and n.lower() not in SENSITIVE)
                for name in sorted(files):
                    path = Path(directory, name)
                    if path.suffix.lower() not in TEXT_EXTENSIONS or name.startswith(".") or path.is_symlink():
                        continue
                    # Deduplicate the absolute path BEFORE the candidate count, the
                    # cap and the read: a file reached through two nested selected
                    # roots must be one candidate, never two that double-count an
                    # unreadable/omitted path or crowd a distinct file out of the bound.
                    if path in seen:
                        duplicates += 1
                        continue
                    seen.add(path)
                    candidates += 1
                    if stopped_by is not None:
                        # Past the ceiling: count, never read. Enumeration stops
                        # counting too at `discovery_bound`, and the omissions
                        # become unknown rather than inventing an exact total.
                        omitted += 1
                        if omitted > discovery_bound:
                            discovery_complete = False
                            break
                        continue
                    if len(documents) >= max_files:
                        stopped_by, omitted = "file_bound", omitted + 1
                        continue
                    if total >= max_total_bytes:
                        stopped_by, omitted = "byte_bound", omitted + 1
                        continue
                    relative = path.relative_to(root).as_posix()
                    scanned += 1
                    try:
                        data, identity = safe_read(root, relative)
                    except (OSError, ValueError):
                        unreadable += 1
                        continue
                    if total + len(data) > max_total_bytes:
                        # Read, then declined: the row is not returned, so the
                        # held bytes never exceed the bound by more than one
                        # file's worth during the read itself.
                        stopped_by, omitted = "byte_bound", omitted + 1
                        continue
                    total += len(data)
                    documents.append((root, relative, data, identity))
                if not discovery_complete:
                    break

        system_rows, system_bytes = [], 0
        try:
            system_data, system_identity = safe_read(self.system_root, "system-facts.json")
        except (OSError, ValueError):
            system_data = None
        if system_data is not None:
            system_rows.append((self.system_root, "system-facts.json",
                                system_data, system_identity))
            system_bytes = len(system_data)

        scan_complete = (discovery_complete and stopped_by is None
                         and unreadable == 0 and walk_errors == 0)
        coverage = {
            "state": "COMPLETE" if scan_complete else "PARTIAL",
            "seam": "legacy_bounded_runtime",
            "bound_scope": "selected_roots",
            "system_wide_completeness_guaranteed": False,
            "roots": [root.as_posix() for root in self.roots],
            "max_files": max_files,
            "max_total_bytes": max_total_bytes,
            "max_file_bytes": MAX_FILE_BYTES,
            "discovery_bound_files": discovery_bound,
            "candidate_files_seen": candidates,
            "files_scanned": scanned,
            "files_indexed": len(documents),
            "user_documents": len(documents),
            "user_bytes": total,
            "system_fact_documents": len(system_rows),
            "system_fact_bytes": system_bytes,
            "documents_returned": len(documents) + len(system_rows),
            "duplicate_paths": duplicates,
            "files_unreadable": unreadable,
            "os_walk_errors": walk_errors,
            "files_excluded_by_bound": omitted,
            "stopped_by": stopped_by,
            "discovery_complete": discovery_complete,
            "scan_complete": scan_complete,
            "corpus_truncated": not scan_complete,
            "files_omitted": omitted if discovery_complete else None,
            "files_omitted_is_exact": discovery_complete,
            "files_omitted_at_least": omitted,
            "note": ("Memory-safety bounds over the roots the caller selected, "
                     "not a system-wide index. The scan is complete only when "
                     "discovery finished, no bound stopped it, no candidate was "
                     "unreadable and no os.walk error occurred; while any of those "
                     "fails every omission count above is a lower bound and an "
                     "empty result is not evidence of absence."),
        }
        return documents + system_rows, coverage

    def documents(self):
        """The collected rows: user documents first, then generated system facts.

        A ceiling now yields a bounded PARTIAL snapshot instead of a refusal; the
        accounting lives in `collection()`. Row shape, order and identity checks
        are unchanged.
        """
        return self.collection()[0]

    def retrieve(self, query: str, top_k: int = None):
        from li.os_retrieval import (CANDIDATES_PER_VARIANT, MAX_VARIANTS, TOP_K,
                                     fused_search_metrics, query_variants)
        top_k = TOP_K if top_k is None else top_k
        variants = query_variants(query)
        rows, coverage = self.collection()
        chunks, identities, roots = [], {}, {}
        for root, relative, data, identity in rows:
            path = root.joinpath(relative).as_posix()
            identities[path], roots[path] = identity, (root, relative)
            lines = data.decode("utf-8").splitlines()
            for start in range(0, len(lines), 45):
                chunks.append(Chunk(path, start + 1, min(start + 60, len(lines)), "\n".join(lines[start:start + 60])))
        terms, hits = set(term for variant in variants for term in tokenize(variant)), []
        dropped = {"no_query_term": 0, "unreadable": 0, "changed_since_index": 0}
        ranked, metrics = fused_search_metrics(chunks, variants, k=top_k,
                                               per_variant=CANDIDATES_PER_VARIANT)
        for score, chunk in ranked:
            if not terms.intersection(tokenize(chunk.text)):
                dropped["no_query_term"] += 1
                continue
            try:
                current = safe_read(*roots[chunk.path])[1]
            except (OSError, ValueError):
                dropped["unreadable"] += 1
                continue
            if current.digest != identities[chunk.path].digest:
                dropped["changed_since_index"] += 1
                continue
            hits.append({"path": chunk.path, "start": chunk.start, "end": chunk.end,
                         "text": chunk.text, "sha256": current.digest, "score": score, "observed_at": now()})

        # Three limits did three different things, and collapsing them into one
        # "truncated" flag would hide the only one a caller can act on: the corpus
        # scan. A short list because `top_k` is 6 is a budget; a short list
        # because the walk stopped at the byte bound means unread files exist,
        # and an empty result from that must never be read as absence. A fourth
        # thing happened here at validation: a candidate that matched at index time
        # can be dropped because the current file turned unreadable or its digest
        # moved since indexing. That is not absence -- it is evidence we found and
        # then could not verify -- so it is disclosed in coverage and blocks an
        # absence claim just as a truncated scan does. The identity/digest/freshness
        # checks above are unchanged; only their accounting is added.
        #
        # `coverage.state` measures the WALK, so it must stay COMPLETE when the walk
        # read everything and only validation lost candidates; overwriting it with
        # PARTIAL would report unread files that exist nowhere. Validation therefore
        # gets its own status beside it, and a caller who asks "was the corpus fully
        # enumerated?" gets a different answer from one who asks "was every retrieved
        # match verified against the current file?" -- which matters most when a valid
        # citation remains and the list therefore looks complete.
        evidence_drops = dropped["unreadable"] + dropped["changed_since_index"]
        coverage["retrieval_evidence_dropped"] = evidence_drops
        coverage["retrieval_dropped_unreadable"] = dropped["unreadable"]
        coverage["retrieval_dropped_changed_since_index"] = dropped["changed_since_index"]
        coverage["retrieval_validation_state"] = "PARTIAL" if evidence_drops else "COMPLETE"
        coverage["retrieval_validation_partial"] = bool(evidence_drops)
        absence_is_evidence = coverage["scan_complete"] and evidence_drops == 0

        partial = coverage["state"] == "PARTIAL"
        if hits:
            message = "Current local evidence follows."
            if partial:
                message = (f"Current local evidence follows from a PARTIAL scan of the selected "
                           f"roots: {coverage['files_indexed']} of "
                           f"{coverage['candidate_files_seen']} candidate files were read; "
                           f"{_omission_phrase(coverage)}. These citations are complete only for "
                           f"what was read.")
        elif partial:
            message = (f"No current local evidence matched this question within a PARTIAL scan: "
                       f"{coverage['files_indexed']} files read; {_omission_phrase(coverage)}. "
                       f"This is not evidence of absence.")
        elif evidence_drops:
            message = (f"No current local evidence matched this question after re-validating the "
                       f"current files: {evidence_drops} match(es) were dropped because the file "
                       f"was unreadable or changed since indexing. This is not evidence of absence.")
        else:
            message = "No current local evidence matched this question."
        # The empty-hits/complete-scan case above already states the dropped count
        # and both reasons; everywhere else a validation loss has to be added to
        # whatever the scan said, because silence here reads as a complete answer.
        if evidence_drops and (hits or partial):
            message = f"{message} {_validation_phrase(coverage, len(hits))}"

        return {"state": "AVAILABLE" if hits else "INSUFFICIENT_EVIDENCE", "query": query,
                "answer_mode": "source_excerpts", "citations": hits,
                "coverage": coverage,
                "absence_is_evidence": absence_is_evidence,
                "retrieval": {"method": "original_first_bm25_rrf", "variants": variants,
                              "variant_limit": MAX_VARIANTS,
                              "query_terms": len(terms),
                              "candidates_per_variant": metrics["candidates_per_variant"],
                              "per_variant_candidates_taken": metrics["per_variant_candidates_taken"],
                              "per_variant_window_exhausted": metrics["per_variant_window_exhausted"],
                              "indexed_chunks": len(chunks),
                              "fused_candidates": metrics["fused_candidates"],
                              "top_k": top_k,
                              "returned": len(hits),
                              "truncated_by_top_k": metrics["truncated_by_result_window"],
                              "dropped": dropped},
                "message": message}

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
                   "provenance": OFFLINE_PROVENANCE}
        receipt_path = self.state / RUNTIME_RECEIPTS_DIRECTORY / (prepared.authority.task_id + ".json")
        payload["receipt_path"] = receipt_path.as_posix()
        with private_directory(receipt_path.parent):
            atomic_json(receipt_path, payload)
        return payload


def selftest(state: Path) -> dict:
    """Shipped behavioral acceptance; failure cannot return success."""
    with private_directory(state):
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
