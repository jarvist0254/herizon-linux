"""Bounded bridge from an authorized task to one canonical Factory attempt.

This module deliberately does not discover, enqueue, or start Factory services.  It
writes a v1 envelope under Local Intelligence state, asks the canonical dispatcher
to validate that *external* draft, and treats a canonical verifier verdict as the
only completion authority.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable, Mapping

from jsonschema import Draft202012Validator


_VERDICTS = {
    "VERIFIED_PASS": "completed",
    "VERIFIED_FAIL": "failed",
    "INDETERMINATE": "partial",
    "ESCALATE": "escalated",
}
_BINDINGS = "factory_bindings.json"


class FactoryAdapterUnsupported(RuntimeError):
    """The current canonical Factory contract cannot safely express this bridge."""


@dataclass(frozen=True)
class FactoryDraft:
    """A schema-valid envelope stored outside the Factory live queue."""

    task_id: str
    local_task_id: str
    path: Path
    sha256: str


@dataclass(frozen=True)
class FactoryObservation:
    """Only observed receipt/verdict state, never an inferred worker success."""

    status: str
    task_id: str
    completed: bool = False
    verdict: str | None = None
    receipt_path: Path | None = None
    verdict_path: Path | None = None
    dispatch_exit: int | None = None
    concerns: tuple[str, ...] = ()

    def evidence(self) -> dict[str, Any]:
        return {
            "factory_task_id": self.task_id,
            "factory_status": self.status,
            "canonical_verdict": self.verdict,
            "receipt_path": str(self.receipt_path) if self.receipt_path else None,
            "verdict_path": str(self.verdict_path) if self.verdict_path else None,
            "dispatch_exit": self.dispatch_exit,
            "concerns": list(self.concerns),
        }


class FactoryAdapter:
    """Prepare, preflight, dispatch once, and observe canonical Factory evidence."""

    def __init__(
        self,
        factory_root: str | Path,
        state_root: str | Path,
        *,
        process_runner: Callable[..., Any] | None = None,
        timeout: int = 600,
    ):
        self.factory_root = Path(factory_root).resolve()
        self.state_root = Path(state_root).resolve()
        try:
            self.state_root.relative_to(self.factory_root)
        except ValueError:
            try:
                self.factory_root.relative_to(self.state_root)
            except ValueError:
                pass
            else:
                raise ValueError("Factory adapter state and Factory control overlap")
        else:
            raise ValueError("Factory adapter state and Factory control overlap")
        self.timeout = int(timeout)
        if not 30 <= self.timeout <= 7200:
            raise ValueError(
                "Factory adapter timeout must be between 30 and 7200 seconds"
            )
        self.dispatcher = self.factory_root / "dispatch_agy.py"
        self.schema_path = self.factory_root / "schemas" / "task_envelope.schema.json"
        if not self.dispatcher.is_file() or not self.schema_path.is_file():
            raise ValueError(
                "Factory root lacks canonical dispatcher or task-envelope schema"
            )
        self.state_root.mkdir(parents=True, exist_ok=True)
        self.drafts_root = self.state_root / "factory_drafts"
        self.drafts_root.mkdir(parents=True, exist_ok=True)
        self._bindings_path = self.state_root / _BINDINGS
        self._lock = threading.RLock()
        self._process_runner = process_runner or self._run_process_without_killing
        schema = self._read_json(self.schema_path, label="Factory schema")
        self._validator = Draft202012Validator(schema)

    @staticmethod
    def _require_supported() -> None:
        raise FactoryAdapterUnsupported(
            "Current canonical Factory v1 requires shell-string acceptance commands "
            "and cannot bind argv or pinned acceptance checks; Factory dispatch is disabled "
            "until a separately reviewed canonical contract upgrade."
        )

    @staticmethod
    def _read_json(path: Path, *, label: str) -> dict[str, Any]:
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ValueError(f"{label} is unreadable JSON: {path}") from error
        if not isinstance(value, dict):
            raise ValueError(f"{label} must be a JSON object: {path}")
        return value

    @staticmethod
    def _write_json_atomically(path: Path, value: Mapping[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(value, handle, sort_keys=True, indent=2)
                handle.write("\n")
            os.replace(temporary, path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    def _bindings(self) -> dict[str, dict[str, Any]]:
        if not self._bindings_path.exists():
            return {}
        value = self._read_json(self._bindings_path, label="Factory binding state")
        if not all(
            isinstance(key, str) and isinstance(item, dict)
            for key, item in value.items()
        ):
            raise ValueError("Factory binding state is malformed")
        return value

    def _save_bindings(self, bindings: Mapping[str, dict[str, Any]]) -> None:
        self._write_json_atomically(self._bindings_path, bindings)

    def _under(self, child: Path, parent: Path) -> bool:
        try:
            child.relative_to(parent)
            return True
        except ValueError:
            return False

    def _project_root(self, task: Mapping[str, Any]) -> Path:
        root_value = task.get("root")
        if not isinstance(root_value, str) or not root_value:
            raise ValueError("Factory task root must be a nonempty string")
        root = Path(root_value).resolve()
        if not root.is_dir():
            raise ValueError("Factory task root must be an existing directory")
        if (
            self._under(root, self.factory_root)
            or self._under(root, self.state_root)
            or self._under(self.state_root, root)
        ):
            raise ValueError(
                "Factory task root cannot overlap Factory control or adapter state"
            )
        return root

    @staticmethod
    def _relative_path(value: Any, *, root: Path, label: str) -> tuple[str, Path]:
        windows, posix = PureWindowsPath(str(value)), PurePosixPath(str(value))
        if (
            not isinstance(value, str)
            or not value
            or windows.is_absolute()
            or windows.drive
            or windows.root
            or posix.is_absolute()
            or any(part == ".." for part in windows.parts + posix.parts)
        ):
            raise ValueError(
                f"Factory {label} must be a nonempty project-relative path"
            )
        candidate = (root / value).resolve(strict=False)
        try:
            relative = candidate.relative_to(root)
        except ValueError as error:
            raise ValueError(
                f"Factory {label} escapes the registered project"
            ) from error
        if not relative.parts or any(part in {".", ".."} for part in relative.parts):
            raise ValueError(f"Factory {label} is invalid")
        return relative.as_posix(), candidate

    def _task_id(
        self, task: Mapping[str, Any], bindings: Mapping[str, dict[str, Any]]
    ) -> str:
        task_value = task.get("id")
        digest = task.get("request_sha256")
        if not isinstance(task_value, str) or not task_value:
            raise ValueError("Factory task must have a durable local task id")
        if not isinstance(digest, str) or len(digest) != 64:
            raise ValueError("Factory task must have a request SHA-256")
        existing = bindings.get(task_value)
        if existing:
            if existing.get("request_sha256") != digest:
                raise ValueError(
                    "Factory task ID is already bound to a different request"
                )
            canonical = existing.get("task_id")
            if isinstance(canonical, str):
                return canonical
            raise ValueError("Factory task binding is malformed")
        created = task.get("created_at")
        day = date.today().strftime("%Y%m%d")
        if isinstance(created, str) and len(created) >= 10:
            candidate = created[:10].replace("-", "")
            if len(candidate) == 8 and candidate.isdigit():
                day = candidate
        used = {
            item.get("task_id")
            for item in bindings.values()
            if isinstance(item.get("task_id"), str)
        }
        for suffix in range(1, 1000):
            canonical = f"LI-{day}-{suffix:03d}"
            if canonical in used:
                continue
            if any(
                (self.factory_root / folder / f"{canonical}.attempt1.json").exists()
                for folder in ("receipts", "verdicts")
            ) or any(
                (self.factory_root / folder / f"{canonical}.json").exists()
                for folder in ("escalations",)
            ):
                continue
            return canonical
        raise ValueError("No canonical Factory task ID remains for this day")

    @staticmethod
    def _artifact_kind(path: Path) -> str:
        return {
            ".json": "json",
            ".jsonl": "jsonl",
            ".yaml": "yaml",
            ".yml": "yaml",
            ".py": "python",
        }.get(path.suffix.lower(), "text")

    def _envelope(
        self, task: Mapping[str, Any], *, canonical_id: str, root: Path
    ) -> dict[str, Any]:
        objective = task.get("objective")
        if not isinstance(objective, str) or not 20 <= len(objective) <= 2000:
            raise ValueError("Factory objective must be 20 through 2000 characters")
        artifacts = task.get("expected_artifacts")
        checks = task.get("checks")
        capabilities = task.get("capabilities")
        if not isinstance(artifacts, tuple) or not artifacts:
            raise ValueError("Factory task requires declared artifacts")
        if not isinstance(checks, tuple):
            raise ValueError("Factory checks must be a tuple")
        if not isinstance(capabilities, tuple) or "factory" not in capabilities:
            raise ValueError("Factory task requires the factory capability")
        declared: list[dict[str, Any]] = []
        artifact_commands: list[dict[str, Any]] = []
        assertions: list[str] = []
        for artifact in artifacts:
            relative, absolute = self._relative_path(
                artifact, root=root, label="artifact"
            )
            declared.append(
                {
                    "path": str(absolute),
                    "min_bytes": 1,
                    "must_be_valid": self._artifact_kind(absolute),
                }
            )
            artifact_commands.append(
                {
                    "cmd": (
                        f'{sys.executable} -c "from pathlib import Path; import sys; '
                        f'sys.exit(0 if Path({str(absolute)!r}).is_file() else 1)"'
                    ),
                    "expect_exit": 0,
                    "timeout_seconds": min(self.timeout, 600),
                }
            )
            assertions.append(
                f"Declared artifact {relative} exists and is independently valid."
            )
        check_commands: list[dict[str, Any]] = []
        for check in checks:
            if not isinstance(check, dict) or set(check) - {"kind", "target"}:
                raise ValueError("Factory checks must be exact kind/target objects")
            if check.get("kind") != "pytest":
                raise ValueError("Factory supports only declared pytest checks")
            relative, absolute = self._relative_path(
                check.get("target"), root=root, label="check target"
            )
            check_commands.append(
                {
                    "cmd": f'{sys.executable} -m pytest "{absolute}"',
                    "expect_exit": 0,
                    "timeout_seconds": min(self.timeout, 600),
                }
            )
            assertions.append(f"Declared pytest check {relative} exits zero.")
        envelope = {
            "schema": "factory/task_envelope/v1",
            "task_id": canonical_id,
            "revision": 1,
            "objective": objective,
            "role": "IMPLEMENTER",
            "inputs": [{"path": str(root), "snapshot_class": "LIVE"}],
            "allowed_paths": [str(root)],
            "forbidden_paths": [str(self.factory_root), str(self.state_root)],
            "snapshot_paths": [str(root)],
            "expected_artifacts": declared,
            "acceptance_commands": artifact_commands + check_commands,
            "acceptance_assertions": assertions,
            "may_modify": "write" in capabilities,
            "may_create": True,
            "may_delete": False,
            "max_retries": 0,
            "timeout_seconds": self.timeout,
            "timeout_policy": "ESCALATE",
            "escalation_conditions": [
                "The canonical verifier cannot produce VERIFIED_PASS.",
                "The declared project scope, artifact, or check is unreadable.",
                "The Factory direct dispatcher times out or rejects this envelope.",
            ],
            "requires_independent_audit": False,
            "certification_authority": "DETERMINISTIC_VERIFIER",
            "enforce_snapshot_scope": True,
            "enforce_expected_creates": True,
            "notes": "Local Intelligence-owned external draft; no scheduler or queue enrollment.",
        }
        errors = sorted(
            error.message for error in self._validator.iter_errors(envelope)
        )
        if errors:
            raise ValueError(
                "Factory draft violates canonical v1 schema: " + "; ".join(errors)
            )
        return envelope

    def prepare(self, task: Mapping[str, Any]) -> FactoryDraft:
        """Persist a stable canonical envelope below LI state, never Factory/envelopes."""
        self._require_supported()
        with self._lock:
            root = self._project_root(task)
            bindings = self._bindings()
            canonical_id = self._task_id(task, bindings)
            local_id = str(task["id"])
            envelope = self._envelope(task, canonical_id=canonical_id, root=root)
            encoded = (json.dumps(envelope, sort_keys=True, indent=2) + "\n").encode(
                "utf-8"
            )
            digest = hashlib.sha256(encoded).hexdigest()
            path = self.drafts_root / f"{canonical_id}.json"
            existing = bindings.get(local_id)
            if existing and existing.get("envelope_sha256") not in {None, digest}:
                raise ValueError("Factory task ID has a conflicting prepared envelope")
            if (
                path.exists()
                and hashlib.sha256(path.read_bytes()).hexdigest() != digest
            ):
                raise ValueError(
                    "Factory draft path is already occupied by different bytes"
                )
            if not path.exists():
                path.write_bytes(encoded)
            bindings[local_id] = {
                "task_id": canonical_id,
                "request_sha256": task["request_sha256"],
                "envelope_sha256": digest,
                "draft_path": str(path),
                "direct_dispatched": bool(
                    existing and existing.get("direct_dispatched")
                ),
                "timed_out": bool(existing and existing.get("timed_out")),
            }
            self._save_bindings(bindings)
            return FactoryDraft(canonical_id, local_id, path, digest)

    @staticmethod
    def _run_process_without_killing(
        command: list[str], *, timeout: int, **_kwargs: Any
    ):
        """Bound a wait without terminating a dispatcher or any child process tree."""
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Intentionally no terminate()/kill(): cancellation must drain/observe.
            raise
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)

    def _command(self, draft: FactoryDraft, *, dry_run: bool) -> list[str]:
        command = [sys.executable, str(self.dispatcher), "--envelope", str(draft.path)]
        if dry_run:
            command.append("--dry-run")
        return command

    def _binding_for(
        self, canonical_id: str
    ) -> tuple[str | None, dict[str, Any] | None, dict[str, dict[str, Any]]]:
        bindings = self._bindings()
        for local_id, binding in bindings.items():
            if binding.get("task_id") == canonical_id:
                return local_id, binding, bindings
        return None, None, bindings

    def dispatch(self, draft: FactoryDraft) -> FactoryObservation:
        """Validate via dry run, then make no more than one direct dispatcher call."""
        self._require_supported()
        with self._lock:
            local_id, binding, bindings = self._binding_for(draft.task_id)
            if local_id != draft.local_task_id or binding is None:
                raise ValueError("Factory draft is not a current adapter-owned binding")
            if binding.get("direct_dispatched"):
                return FactoryObservation(
                    "duplicate",
                    draft.task_id,
                    concerns=("direct dispatch already attempted",),
                )
            try:
                preview = self._process_runner(
                    self._command(draft, dry_run=True), timeout=self.timeout
                )
            except subprocess.TimeoutExpired:
                binding["timed_out"] = True
                self._save_bindings(bindings)
                return FactoryObservation(
                    "timeout",
                    draft.task_id,
                    concerns=("canonical dry-run timed out; no direct dispatch",),
                )
            if getattr(preview, "returncode", 1) != 0:
                return FactoryObservation(
                    "failed",
                    draft.task_id,
                    dispatch_exit=getattr(preview, "returncode", None),
                    concerns=("canonical dry-run rejected the external draft",),
                )
            binding["direct_dispatched"] = True
            self._save_bindings(bindings)
            try:
                direct = self._process_runner(
                    self._command(draft, dry_run=False), timeout=self.timeout
                )
            except subprocess.TimeoutExpired:
                binding["timed_out"] = True
                self._save_bindings(bindings)
                return FactoryObservation(
                    "timeout",
                    draft.task_id,
                    concerns=("direct dispatcher timed out; it was not killed",),
                )
            observed = self.observe(draft.task_id)
            if observed.status == "verifying" and getattr(direct, "returncode", 0) != 0:
                return FactoryObservation(
                    "failed",
                    draft.task_id,
                    receipt_path=observed.receipt_path,
                    verdict_path=observed.verdict_path,
                    dispatch_exit=getattr(direct, "returncode", None),
                    concerns=(
                        "direct dispatcher ended without a canonical terminal verdict",
                    ),
                )
            return FactoryObservation(
                observed.status,
                observed.task_id,
                observed.completed,
                observed.verdict,
                observed.receipt_path,
                observed.verdict_path,
                getattr(direct, "returncode", None),
                observed.concerns,
            )

    def observe(
        self, task_id: str, *, cancel_requested: bool = False
    ) -> FactoryObservation:
        """Read canonical evidence only.  A receipt never substitutes for a verdict."""
        self._require_supported()
        with self._lock:
            _local_id, binding, _bindings = self._binding_for(task_id)
            receipt_path = self.factory_root / "receipts" / f"{task_id}.attempt1.json"
            verdict_path = self.factory_root / "verdicts" / f"{task_id}.attempt1.json"
            escalation_path = self.factory_root / "escalations" / f"{task_id}.json"
            concerns: list[str] = []
            receipt: dict[str, Any] | None = None
            if receipt_path.exists():
                try:
                    receipt = self._read_json(
                        receipt_path, label="Factory worker receipt"
                    )
                except ValueError:
                    concerns.append("worker receipt is unreadable")
            verdict: str | None = None
            if verdict_path.exists():
                try:
                    verdict = self._read_json(
                        verdict_path, label="Factory verifier verdict"
                    ).get("verdict")
                except ValueError:
                    concerns.append("canonical verdict is unreadable")
            if cancel_requested:
                concerns.append(
                    "cancellation requested; dispatcher was only observed, never killed"
                )
                return FactoryObservation(
                    "cancel_requested",
                    task_id,
                    verdict=verdict if isinstance(verdict, str) else None,
                    receipt_path=receipt_path if receipt else None,
                    verdict_path=verdict_path if verdict_path.exists() else None,
                    concerns=tuple(concerns),
                )
            if receipt and receipt.get("provisional") is True:
                concerns.append(
                    "receipt remains provisional; worker completion is NOT_CHECKED"
                )
                return FactoryObservation(
                    "verifying",
                    task_id,
                    receipt_path=receipt_path,
                    verdict_path=verdict_path if verdict_path.exists() else None,
                    concerns=tuple(concerns),
                )
            if isinstance(verdict, str) and verdict in _VERDICTS:
                status = _VERDICTS[verdict]
                return FactoryObservation(
                    status,
                    task_id,
                    status == "completed",
                    verdict,
                    receipt_path if receipt else None,
                    verdict_path,
                    concerns=tuple(concerns),
                )
            if verdict is not None:
                concerns.append("canonical verdict is unknown")
                return FactoryObservation(
                    "partial",
                    task_id,
                    receipt_path=receipt_path if receipt else None,
                    verdict_path=verdict_path,
                    concerns=tuple(concerns),
                )
            if receipt:
                if receipt.get("status") == "SUCCESS":
                    concerns.append("worker SUCCESS is awaiting canonical verification")
                    return FactoryObservation(
                        "verifying",
                        task_id,
                        receipt_path=receipt_path,
                        concerns=tuple(concerns),
                    )
                concerns.append("worker receipt is not a verified completion")
                return FactoryObservation(
                    "partial",
                    task_id,
                    receipt_path=receipt_path,
                    concerns=tuple(concerns),
                )
            if escalation_path.exists():
                return FactoryObservation(
                    "escalated", task_id, concerns=("canonical escalation observed",)
                )
            if binding and binding.get("timed_out"):
                return FactoryObservation(
                    "timeout", task_id, concerns=("bounded dispatcher wait timed out",)
                )
            return FactoryObservation(
                "verifying",
                task_id,
                concerns=("canonical receipt and verdict are NOT_CHECKED",),
            )

    def execute(self, task: Mapping[str, Any]) -> FactoryObservation:
        draft = self.prepare(task)
        dispatched = self.dispatch(draft)
        if dispatched.status == "duplicate":
            return self.observe(draft.task_id)
        return dispatched


__all__ = [
    "FactoryAdapter",
    "FactoryAdapterUnsupported",
    "FactoryDraft",
    "FactoryObservation",
]
