"""Independent artifact and declared-pytest verification for authorized tasks."""
from __future__ import annotations

import hashlib
import importlib.metadata
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import stat
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass


_MAX_OUTPUT = 16 * 1024
_ZERO_DIGEST = "0" * 64
_PYTEST_BOOTSTRAP = (
    "import sys;"
    "sys.path.insert(0,sys.argv.pop(1));"
    "from pytest import main;"
    "raise SystemExit(main())"
)


@dataclass(frozen=True)
class ArtifactVerification:
    path: str
    status: str
    sha256: str | None
    bytes: int
    detail: str = ""


@dataclass(frozen=True)
class CheckVerification:
    kind: str
    target: str
    outcome: str
    exit_code: int | None
    output: str


@dataclass(frozen=True)
class VerificationResult:
    outcome: str
    artifacts: tuple[ArtifactVerification, ...]
    checks: tuple[CheckVerification, ...]
    concerns: tuple[str, ...] = ()


class _ArtifactFailure(Exception):
    def __init__(self, status: str, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _relative_parts(value: object) -> tuple[str, tuple[str, ...]]:
    if (
        not isinstance(value, str)
        or not value.strip()
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise _ArtifactFailure("invalid_path", "declaration is not project-relative")
    windows = PureWindowsPath(value)
    posix = PurePosixPath(value.replace("\\", "/"))
    if (
        windows.drive
        or windows.root
        or posix.is_absolute()
        or ".." in posix.parts
        or any(
            ":" in part
            or part.endswith((".", " "))
            or PureWindowsPath(part).is_reserved()
            for part in posix.parts
        )
    ):
        raise _ArtifactFailure("invalid_path", "declaration is not project-relative")
    name = "/".join(posix.parts)
    if not name:
        raise _ArtifactFailure("invalid_path", "declaration is not project-relative")
    return name, tuple(posix.parts)


def _identity(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _is_link_or_reparse(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & 0x400
    )


def _absolute_root(value: str | Path) -> Path:
    root = Path(value)
    if not root.is_absolute():
        raise ValueError("verification root must be an existing absolute directory")
    return Path(os.path.abspath(root))


def _safe_windows_root(value: str | Path) -> Path:
    root = _absolute_root(value)
    current = Path(root.anchor)
    try:
        for part in root.parts[1:]:
            current /= part
            info = current.lstat()
            if _is_link_or_reparse(info):
                raise ValueError(
                    "verification root cannot traverse a link or reparse point"
                )
    except OSError as error:
        raise ValueError(
            "verification root must be an existing absolute directory"
        ) from error
    if not root.is_dir():
        raise ValueError("verification root must be an existing absolute directory")
    return root.resolve()


def _directory_identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _open_posix_root(root: Path) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    descriptor = None
    try:
        descriptor = os.open(root.anchor, flags | nofollow)
        for component in root.parts[1:]:
            entry = os.stat(component, dir_fd=descriptor, follow_symlinks=False)
            if _is_link_or_reparse(entry):
                raise ValueError(
                    "verification root cannot traverse a link or reparse point"
                )
            if not stat.S_ISDIR(entry.st_mode):
                raise ValueError("verification root must be a directory")
            child = os.open(component, flags | nofollow, dir_fd=descriptor)
            opened = os.fstat(child)
            if _directory_identity(entry) != _directory_identity(opened):
                os.close(child)
                raise ValueError("verification root changed while it was opened")
            os.close(descriptor)
            descriptor = child
        return descriptor
    except (OSError, ValueError) as error:
        if descriptor is not None:
            os.close(descriptor)
        if isinstance(error, ValueError):
            raise
        raise ValueError(
            "verification root must pre-exist without links or reparse points"
        ) from error


@dataclass(frozen=True)
class _HeldRoot:
    path: Path
    descriptor: int | None
    identity: tuple[int, int]

    def binding_failure(self) -> _ArtifactFailure | None:
        if self.descriptor is None:
            try:
                current = _safe_windows_root(self.path).stat()
            except ValueError as error:
                status = "unsafe_link" if "link or reparse" in str(error) else "changed"
                return _ArtifactFailure(status, str(error))
            if _directory_identity(current) != self.identity:
                return _ArtifactFailure("changed", "verification root identity changed")
            return None
        try:
            current = _open_posix_root(self.path)
        except ValueError as error:
            status = "unsafe_link" if "link or reparse" in str(error) else "changed"
            return _ArtifactFailure(status, str(error))
        try:
            if _directory_identity(os.fstat(current)) != self.identity:
                return _ArtifactFailure("changed", "verification root identity changed")
        finally:
            os.close(current)
        return None


@contextmanager
def _held_root(value: str | Path):
    root = _absolute_root(value)
    if os.name == "nt":
        safe = _safe_windows_root(root)
        info = safe.stat()
        yield _HeldRoot(safe, None, _directory_identity(info))
        return
    descriptor = _open_posix_root(root)
    try:
        yield _HeldRoot(root, descriptor, _directory_identity(os.fstat(descriptor)))
    finally:
        os.close(descriptor)


def _same_path(left: Path, right: str | Path) -> bool:
    return os.path.normcase(str(left)) == os.path.normcase(str(_absolute_root(right)))


class TaskVerifier:
    """Reopen declared evidence and certify it independently of worker claims."""

    def __init__(self, *, timeout: float = 300.0, max_output: int = _MAX_OUTPUT):
        if timeout <= 0:
            raise ValueError("verification timeout must be positive")
        self.timeout = float(timeout)
        self.max_output = int(max_output)

    def verify(self, task: dict, project: str | Path) -> VerificationResult:
        with _held_root(project) as root:
            if not _same_path(root.path, task.get("root", project)):
                raise ValueError(
                    "verification root differs from the authorized task root"
                )

            artifacts = tuple(
                self._verify_artifact(root, declaration)
                for declaration in tuple(task.get("expected_artifacts", ()))
            )
            checks = tuple(
                self._verify_check(root, declaration)
                for declaration in tuple(task.get("checks", ()))
            )
            artifacts = tuple(
                self._confirm_artifact_unchanged(root, artifact)
                for artifact in artifacts
            )
            concerns = ()
            if not artifacts and not checks:
                concerns = ("no declared evidence",)
            binding_failure = root.binding_failure()
            if binding_failure is not None:
                artifacts = tuple(
                    ArtifactVerification(
                        artifact.path,
                        binding_failure.status,
                        None,
                        0,
                        binding_failure.detail,
                    )
                    if artifact.status == "verified"
                    else artifact
                    for artifact in artifacts
                )
                checks = tuple(
                    CheckVerification(
                        check.kind,
                        check.target,
                        "INCOMPLETE",
                        check.exit_code,
                        binding_failure.detail,
                    )
                    if check.outcome == "PASS"
                    else check
                    for check in checks
                )
                concerns += ("verification root binding changed",)
            passed = (
                bool(artifacts or checks)
                and all(artifact.status == "verified" for artifact in artifacts)
                and all(check.outcome == "PASS" for check in checks)
            )
            return VerificationResult(
                "PASS" if passed else "FAIL", artifacts, checks, concerns
            )

    def _verify_artifact(
        self, root: _HeldRoot, declaration: object
    ) -> ArtifactVerification:
        name = str(declaration)
        try:
            name, parts = _relative_parts(declaration)
            digest, byte_count = self._read_artifact(root, parts)
            return ArtifactVerification(name, "verified", digest, byte_count)
        except _ArtifactFailure as error:
            return ArtifactVerification(name, error.status, None, 0, error.detail)

    def _confirm_artifact_unchanged(
        self, root: _HeldRoot, artifact: ArtifactVerification
    ) -> ArtifactVerification:
        if artifact.status != "verified":
            return artifact
        try:
            _name, parts = _relative_parts(artifact.path)
            digest, byte_count = self._read_artifact(root, parts)
        except _ArtifactFailure as error:
            return ArtifactVerification(
                artifact.path, error.status, None, 0, error.detail
            )
        if digest != artifact.sha256 or byte_count != artifact.bytes:
            return ArtifactVerification(
                artifact.path,
                "changed",
                None,
                0,
                "artifact changed after declared checks",
            )
        return artifact

    def _read_artifact(
        self, root: _HeldRoot, parts: tuple[str, ...]
    ) -> tuple[str, int]:
        if os.name == "nt":
            return self._read_windows(root.path, parts)
        return self._read_posix(root, parts)

    def _read_posix(self, root: _HeldRoot, parts: tuple[str, ...]) -> tuple[str, int]:
        descriptors: list[int] = []
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        try:
            if root.descriptor is None:
                raise _ArtifactFailure("unreadable", "verified root handle is missing")
            directory = os.dup(root.descriptor)
            descriptors.append(directory)
            for component in parts[:-1]:
                try:
                    entry = os.stat(component, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError as error:
                    raise _ArtifactFailure(
                        "missing", "artifact parent is missing"
                    ) from error
                if _is_link_or_reparse(entry):
                    raise _ArtifactFailure("unsafe_link", "artifact traverses a link")
                if not stat.S_ISDIR(entry.st_mode):
                    raise _ArtifactFailure(
                        "invalid_path", "artifact parent is not a directory"
                    )
                directory = os.open(
                    component,
                    flags | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=directory,
                )
                descriptors.append(directory)
            try:
                entry = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError as error:
                raise _ArtifactFailure(
                    "missing", "declared artifact is missing"
                ) from error
            if _is_link_or_reparse(entry):
                raise _ArtifactFailure("unsafe_link", "declared artifact is a link")
            if not stat.S_ISREG(entry.st_mode):
                raise _ArtifactFailure(
                    "not_regular", "declared artifact is not a regular file"
                )
            descriptor = os.open(
                parts[-1],
                flags
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0),
                dir_fd=directory,
            )
            descriptors.append(descriptor)
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode):
                raise _ArtifactFailure(
                    "not_regular", "declared artifact is not a regular file"
                )
            if _identity(before) != _identity(entry):
                raise _ArtifactFailure(
                    "changed", "artifact identity changed before read"
                )
            digest = hashlib.sha256()
            byte_count = 0
            while True:
                chunk = os.read(descriptor, 64 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                byte_count += len(chunk)
            after = os.fstat(descriptor)
            try:
                current = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError as error:
                raise _ArtifactFailure(
                    "changed", "artifact disappeared during read"
                ) from error
            if (
                _is_link_or_reparse(current)
                or _identity(before) != _identity(after)
                or _identity(before) != _identity(current)
                or byte_count != before.st_size
            ):
                raise _ArtifactFailure("changed", "artifact changed during read")
            return digest.hexdigest(), byte_count
        except _ArtifactFailure:
            raise
        except OSError as error:
            status = "unsafe_link" if error.errno in {40, 62} else "unreadable"
            raise _ArtifactFailure(
                status, f"artifact could not be reopened: {type(error).__name__}"
            ) from error
        finally:
            for descriptor in reversed(descriptors):
                os.close(descriptor)

    def _read_windows(self, root: Path, parts: tuple[str, ...]) -> tuple[str, int]:
        path = root.joinpath(*parts)
        current = root
        try:
            for component in parts:
                current /= component
                info = current.lstat()
                if _is_link_or_reparse(info):
                    raise _ArtifactFailure("unsafe_link", "artifact traverses a link")
            entry = path.lstat()
            if not stat.S_ISREG(entry.st_mode):
                raise _ArtifactFailure(
                    "not_regular", "declared artifact is not a regular file"
                )
            if path.resolve().parent != root and root not in path.resolve().parents:
                raise _ArtifactFailure("invalid_path", "artifact escapes project root")
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
            try:
                before = os.fstat(descriptor)
                if _identity(before) != _identity(entry):
                    raise _ArtifactFailure(
                        "changed", "artifact identity changed before read"
                    )
                digest = hashlib.sha256()
                byte_count = 0
                while True:
                    chunk = os.read(descriptor, 64 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
                    byte_count += len(chunk)
                after = os.fstat(descriptor)
            finally:
                os.close(descriptor)
            current = path.lstat()
            if (
                _is_link_or_reparse(current)
                or _identity(before) != _identity(after)
                or _identity(before) != _identity(current)
                or byte_count != before.st_size
            ):
                raise _ArtifactFailure("changed", "artifact changed during read")
            return digest.hexdigest(), byte_count
        except FileNotFoundError as error:
            raise _ArtifactFailure("missing", "declared artifact is missing") from error
        except _ArtifactFailure:
            raise
        except OSError as error:
            raise _ArtifactFailure(
                "unreadable", f"artifact could not be reopened: {type(error).__name__}"
            ) from error

    def _verify_check(self, root: _HeldRoot, declaration: object) -> CheckVerification:
        if not isinstance(declaration, dict):
            return CheckVerification(
                "invalid", "", "INCOMPLETE", None, "check is not an object"
            )
        kind = declaration.get("kind")
        target = declaration.get("target")
        if kind != "pytest" or not isinstance(target, str):
            return CheckVerification(
                str(kind),
                str(target or ""),
                "INCOMPLETE",
                None,
                "only an exact declared pytest target is supported",
            )
        try:
            name, parts = _relative_parts(target.split("::", 1)[0])
            before, _ = self._read_artifact(root, parts)
        except _ArtifactFailure as error:
            return CheckVerification(kind, target, "INCOMPLETE", None, error.detail)
        trusted_pytest = self._trusted_pytest_root(root.path)
        if trusted_pytest is None:
            return CheckVerification(
                kind,
                target,
                "INCOMPLETE",
                None,
                "trusted pytest distribution is unavailable",
            )
        command = [
            sys.executable,
            "-I",
            "-B",
            "-c",
            _PYTEST_BOOTSTRAP,
            str(trusted_pytest),
            "-q",
            "--noconftest",
            "-c",
            os.devnull,
            "-p",
            "no:cacheprovider",
            "--",
            target,
        ]
        process_options = {
            "cwd": root.path,
            "capture_output": True,
            "text": True,
            "timeout": self.timeout,
            "check": False,
            "env": self._pytest_environment(),
        }
        if root.descriptor is not None:
            anchored_cwd = Path(f"/proc/self/fd/{root.descriptor}")
            if not anchored_cwd.is_dir():
                return CheckVerification(
                    kind,
                    target,
                    "INCOMPLETE",
                    None,
                    "platform cannot anchor pytest to the verified root handle",
                )
            process_options["cwd"] = anchored_cwd
            process_options["pass_fds"] = (root.descriptor,)
        try:
            process = subprocess.run(command, **process_options)
        except subprocess.TimeoutExpired as error:
            output = self._bounded_join(error.stdout, error.stderr)
            return CheckVerification(kind, target, "TIMEOUT", None, output)
        output = self._bounded(process.stdout + process.stderr)
        try:
            after, _ = self._read_artifact(root, parts)
        except _ArtifactFailure as error:
            return CheckVerification(
                kind, target, "INCOMPLETE", process.returncode, error.detail
            )
        if before != after:
            return CheckVerification(
                kind,
                target,
                "INCOMPLETE",
                process.returncode,
                "declared pytest target changed while the check ran",
            )
        return CheckVerification(
            kind,
            target,
            "PASS" if process.returncode == 0 else "FAIL",
            process.returncode,
            output,
        )

    @staticmethod
    def _pytest_environment() -> dict[str, str]:
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith(("PYTHON", "PYTEST"))
        }
        environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        return environment

    @staticmethod
    def _trusted_pytest_root(project: Path) -> Path | None:
        project = Path(os.path.abspath(project))
        candidates = []
        try:
            distributions = importlib.metadata.distributions(name="pytest")
            for distribution in distributions:
                candidate = Path(distribution.locate_file("")).resolve()
                if candidate == project or project in candidate.parents:
                    continue
                if candidate == project or candidate in project.parents:
                    continue
                if not (candidate / "pytest" / "__init__.py").is_file():
                    continue
                if not (candidate / "_pytest").is_dir():
                    continue
                candidates.append(candidate)
        except (OSError, ValueError, importlib.metadata.PackageNotFoundError):
            return None
        return min(candidates, key=lambda value: str(value)) if candidates else None

    def _bounded(self, output: str | bytes) -> str:
        if isinstance(output, bytes):
            raw = output
        else:
            raw = output.encode("utf-8", "replace")
        if len(raw) <= self.max_output:
            return raw.decode("utf-8", "replace")
        removed = len(raw) - self.max_output
        return (
            raw[-self.max_output :].decode("utf-8", "replace")
            + f"\n[truncated {removed} bytes]"
        )

    def _bounded_join(self, *values: str | bytes | None) -> str:
        raw = b"".join(
            value
            if isinstance(value, bytes)
            else str(value or "").encode("utf-8", "replace")
            for value in values
        )
        return self._bounded(raw)


__all__ = [
    "ArtifactVerification",
    "CheckVerification",
    "TaskVerifier",
    "VerificationResult",
]
