"""HZ-043 -- the Factory boundary: reuse the existing bridge, create no parallel queue.

``ARCHITECTURE.md`` §12 says a lane may not create a parallel implementation when an
equivalent exists, and ``docs/verification/2026-09-24-hz004-source-map-and-file-ownership.md``
already records ``li/factory_adapter.py`` as *"read-only reused by HZ-043; no parallel
queue"*.  So this module does exactly two things, both auditable:

1. :func:`inspect_factory_bridge` reads ``li/factory_adapter.py`` with :mod:`ast` -- no
   import, no construction, no subprocess -- and produces a :class:`BridgeMap` of its real
   surface with the ``file:line`` of every entry point (:func:`BridgeMap.file_line_map`).
   The map is what the lane cites instead of a description of the bridge from memory.
2. :class:`WindowsFactoryBridge` wraps a *caller-supplied* adapter and delegates every
   call to it.  It cannot build a ``FactoryAdapter`` itself (construction would create
   ``factory_drafts/`` and ``factory_bindings.json`` under a state root), it holds no
   thread, no queue and no subprocess, and it exposes no enqueue-shaped method.

The two properties that make "no parallel queue" a claim rather than an assertion are
:func:`assert_no_parallel_queue` (a source scan of ``li/windows_lane/`` for
queue/scheduler/worker/dispatch-loop and queue-ish module imports, returning a typed
:data:`QueueFreeProof`) and :func:`assert_bridge_surface_reused` (every entry point named
by :func:`hz043_expected_entry_points` must exist at a real line in the bridge, and the
wrapper must delegate rather than reimplement it).

One measured fact worth stating plainly rather than hiding:
``li/factory_adapter.py`` gates every entry point behind
:meth:`~li.factory_adapter.FactoryAdapter._require_supported`, which raises
``FactoryAdapterUnsupported`` unconditionally.  The real bridge is a refused path today --
the JARVIS ledger calls that ``BLOCKED_SAFE`` -- so a Windows-lane wrapper that silently
"worked" would be the suspicious result, not this one.

stdlib only; Python 3.10 and 3.12.
"""
from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

#: The bridge, located relative to this file so the map points at the same source the lane
#: is installed beside.
BRIDGE_RELPATH = "li/factory_adapter.py"

#: The public surface a caller may use.  ``execute`` is the composition of the other three.
EXPECTED_ENTRY_POINTS: tuple[str, ...] = ("prepare", "dispatch", "observe", "execute")

#: The gate that makes every one of them refuse today, and the reason this lane must not
#: build a second bridge that "works".
REFUSAL_GATE = "_require_supported"
REFUSAL_EXCEPTION = "FactoryAdapterUnsupported"

#: Names that would mean this lane grew its own queue.  ``factory_adapter`` itself uses
#: ``threading.RLock`` and ``subprocess.Popen`` *inside the canonical bridge*; a lane copy
#: would be a second scheduler wearing the same words.
FORBIDDEN_IDENTIFIERS: frozenset[str] = frozenset(
    {
        "enqueue", "dequeue", "put_nowait", "get_nowait", "schedule", "reschedule",
        "dispatch_loop", "worker_loop", "run_queue", "claim_task", "TaskQueue",
        "Scheduler", "Queue", "PriorityQueue", "SimpleQueue", "ThreadPoolExecutor",
        "ProcessPoolExecutor", "Thread", "RLock", "Lock", "BoundedSemaphore",
    }
)
#: Imports that would mean the same thing.
FORBIDDEN_IMPORT_ROOTS: frozenset[str] = frozenset(
    {"queue", "asyncio", "threading", "concurrent.futures", "multiprocessing", "subprocess"}
)

#: Base classes that would make a lane class a queue or a scheduler by inheritance.
FORBIDDEN_BASE_NAMES: frozenset[str] = frozenset(
    {"Queue", "SimpleQueue", "PriorityQueue", "LifoQueue", "Deque", "Thread",
     "Executor", "ThreadPoolExecutor", "ProcessPoolExecutor"}
)

BRIDGE_STATE_ARTEFACTS: tuple[str, ...] = ("factory_bindings.json", "factory_drafts")


class FactoryBoundaryViolation(AssertionError):
    """The lane grew a queue, or the bridge it claims to reuse is not the real surface."""


class BridgeUnreachable(RuntimeError):
    """The bridge source could not be read, so no claim about it may be made."""


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def bridge_source_path(*, root: Path | str | None = None) -> Path:
    base = Path(root) if root is not None else repo_root()
    path = (base / BRIDGE_RELPATH).resolve()
    if not path.is_file():
        raise BridgeUnreachable(f"{path} is not a readable file")
    return path


# --------------------------------------------------------------------------------------
# The read-only map
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class BridgeSymbol:
    """One definition in the bridge, with the line a reviewer can jump to."""

    name: str
    kind: str
    line: int
    end_line: int
    parent: str | None
    decorators: tuple[str, ...]
    is_static: bool
    doc_first_line: str

    def __post_init__(self) -> None:
        if self.kind not in {"class", "function", "method"}:
            raise ValueError("kind must be class, function or method")
        if self.line < 1 or self.end_line < self.line:
            raise ValueError("line range is invalid")

    @property
    def qualified(self) -> str:
        return f"{self.parent}.{self.name}" if self.parent else self.name

    @property
    def refuses_at_construction(self) -> bool:
        """Name-only view: this symbol *is* the refusal gate."""
        return self.name == REFUSAL_GATE

    def to_public_dict(self) -> dict[str, object]:
        return {
            "name": self.qualified,
            "kind": self.kind,
            "line": self.line,
            "end_line": self.end_line,
            "decorators": list(self.decorators),
            "is_static": self.is_static,
            "doc_first_line": self.doc_first_line,
        }


@dataclass(frozen=True)
class BridgeMap:
    """The existing bridge's surface, as read from source."""

    path: str
    relpath: str
    line_count: int
    symbols: tuple[BridgeSymbol, ...]
    refusal_gate_lines: Mapping[str, int]
    called_from: Mapping[str, tuple[int, ...]]
    state_artefacts: tuple[str, ...]
    source_sha256: str

    def symbol(self, name: str) -> BridgeSymbol | None:
        for candidate in self.symbols:
            if candidate.name == name or candidate.qualified == name:
                return candidate
        return None

    def entry_points(self) -> tuple[BridgeSymbol, ...]:
        return tuple(
            symbol
            for symbol in self.symbols
            if symbol.kind == "method" and symbol.name in EXPECTED_ENTRY_POINTS
        )

    def classes(self) -> tuple[BridgeSymbol, ...]:
        return tuple(symbol for symbol in self.symbols if symbol.kind == "class")

    def file_line_map(self) -> tuple[str, ...]:
        """``relpath:LINE name`` for every definition, in source order."""
        return tuple(
            f"{self.relpath}:{symbol.line} {symbol.qualified}" for symbol in self.symbols
        )

    def entry_point_map(self) -> tuple[str, ...]:
        return tuple(
            f"{self.relpath}:{symbol.line} {symbol.qualified}()"
            for symbol in self.entry_points()
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "relpath": self.relpath,
            "source_sha256": self.source_sha256,
            "line_count": self.line_count,
            "classes": [symbol.to_public_dict() for symbol in self.classes()],
            "symbols": [symbol.to_public_dict() for symbol in self.symbols],
            "entry_points": [symbol.to_public_dict() for symbol in self.entry_points()],
            "refusal_gate": {
                "name": REFUSAL_GATE,
                "defines": dict(sorted(self.refusal_gate_lines.items())),
                "called_from": {
                    key: list(value) for key, value in sorted(self.called_from.items())
                },
                "raises": REFUSAL_EXCEPTION,
            },
            "bridge_state_artefacts": list(self.state_artefacts),
        }

    def render(self) -> str:
        lines = [f"Factory bridge map: {self.relpath} ({self.line_count} lines, {self.source_sha256[:12]})"]
        width = max(len(symbol.qualified) for symbol in self.symbols)
        for symbol in self.symbols:
            lines.append(f"  {self.relpath}:{symbol.line:<5} {symbol.qualified:<{width}} {symbol.kind}")
        return "\n".join(lines)


def _doc_first_line(node: ast.AST) -> str:
    doc = ast.get_docstring(node)  # type: ignore[arg-type]
    if not doc:
        return ""
    return doc.strip().splitlines()[0][:200]


def _decorator_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, ...]:
    out: list[str] = []
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Name):
            out.append(target.id)
        elif isinstance(target, ast.Attribute):
            out.append(target.attr)
    return tuple(out)


def _gate_call_lines(node: ast.AST) -> tuple[int, ...]:
    """Absolute line numbers inside ``node`` where the refusal gate is called.

    Read straight off the file-level tree, so a multi-line ``def`` signature cannot shift
    the numbers the way a re-parsed source fragment would.
    """
    found: set[int] = set()
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        func = child.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name == REFUSAL_GATE:
            found.add(child.lineno)
    return tuple(sorted(found))


def inspect_factory_bridge(*, root: Path | str | None = None) -> BridgeMap:
    """Parse the bridge with :mod:`ast`.  Read-only: nothing is imported or executed."""
    path = bridge_source_path(root=root)
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    symbols: list[BridgeSymbol] = []
    method_nodes: dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            symbols.append(
                BridgeSymbol(
                    name=node.name, kind="class", line=node.lineno,
                    end_line=node.end_lineno or node.lineno, parent=None,
                    decorators=(), is_static=False, doc_first_line=_doc_first_line(node),
                )
            )
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    decorators = _decorator_names(member)
                    qualified = f"{node.name}.{member.name}"
                    symbols.append(
                        BridgeSymbol(
                            name=member.name, kind="method", line=member.lineno,
                            end_line=member.end_lineno or member.lineno, parent=node.name,
                            decorators=decorators,
                            is_static="staticmethod" in decorators,
                            doc_first_line=_doc_first_line(member),
                        )
                    )
                    method_nodes[qualified] = member
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append(
                BridgeSymbol(
                    name=node.name, kind="function", line=node.lineno,
                    end_line=node.end_lineno or node.lineno, parent=None,
                    decorators=_decorator_names(node),
                    is_static="staticmethod" in _decorator_names(node),
                    doc_first_line=_doc_first_line(node),
                )
            )
            method_nodes[node.name] = node
    base = Path(root) if root is not None else repo_root()
    try:
        relpath = str(path.resolve().relative_to(base.resolve()))
    except ValueError:  # pragma: no cover - the path is derived from the root
        relpath = path.name
    relpath = relpath.replace("\\", "/")

    gate_lines = {
        symbol.qualified: symbol.line
        for symbol in symbols
        if symbol.name == REFUSAL_GATE
    }
    called_from: dict[str, tuple[int, ...]] = {}
    for qualified, member in sorted(method_nodes.items()):
        hits = _gate_call_lines(member)
        if hits:
            called_from[f"{qualified}()"] = hits
    return BridgeMap(
        path=str(path),
        relpath=relpath,
        line_count=len(source.splitlines()),
        symbols=tuple(symbols),
        refusal_gate_lines=gate_lines,
        called_from=called_from,
        state_artefacts=tuple(
            artefact for artefact in BRIDGE_STATE_ARTEFACTS if artefact in source
        ),
        source_sha256=hashlib.sha256(source.encode("utf-8")).hexdigest(),
    )


# --------------------------------------------------------------------------------------
# The delegating wrapper
# --------------------------------------------------------------------------------------

class WindowsFactoryBridge:
    """Delegates one authorized task to the canonical bridge.  Owns nothing else.

    The adapter is injected, because constructing ``FactoryAdapter`` would create
    ``factory_drafts/`` and ``factory_bindings.json`` under a state root -- an effect this
    lane is not entitled to make.  Every method here is one call through to the delegate,
    and the number of calls is recorded so a test can show that the wrapper did the work
    by delegation rather than by reimplementation.
    """

    #: The surface this wrapper mirrors, taken from the map rather than hardcoded twice.
    DELEGATED_METHODS: tuple[str, ...] = EXPECTED_ENTRY_POINTS

    def __init__(self, adapter: object) -> None:
        if adapter is None:
            raise ValueError(
                "an adapter must be supplied; this wrapper never builds a FactoryAdapter "
                "itself because construction writes under a state root"
            )
        missing = [
            name for name in self.DELEGATED_METHODS if not callable(getattr(adapter, name, None))
        ]
        if missing:
            raise ValueError(
                f"the injected bridge lacks {missing}; HZ-043 wraps the existing surface, "
                "it does not invent one"
            )
        self._adapter = adapter
        self.delegated_calls: list[tuple[str, int]] = []

    @property
    def adapter(self) -> object:
        return self._adapter

    @property
    def call_count(self) -> int:
        return len(self.delegated_calls)

    def _delegate(self, name: str, *args: object, **kwargs: object) -> object:
        if name not in self.DELEGATED_METHODS:
            raise AttributeError(
                f"{name} is not part of the reused bridge surface; this wrapper exposes no "
                "enqueue, schedule or worker entry point"
            )
        self.delegated_calls.append((name, len(args)))
        return getattr(self._adapter, name)(*args, **kwargs)

    def prepare(self, task: Mapping[str, object]) -> object:
        return self._delegate("prepare", task)

    def dispatch(self, draft: object) -> object:
        return self._delegate("dispatch", draft)

    def observe(self, task_id: str, *, cancel_requested: bool = False) -> object:
        return self._delegate("observe", task_id, cancel_requested=cancel_requested)

    def execute(self, task: Mapping[str, object]) -> object:
        return self._delegate("execute", task)

    def evidence(self) -> dict[str, object]:
        """What this wrapper can prove about itself: only that it forwarded."""
        return {
            "delegated_calls": [[name, arity] for name, arity in self.delegated_calls],
            "exposed_methods": sorted(
                name
                for name in dir(self)
                if not name.startswith("_") and callable(getattr(self, name))
            ),
            "owns_queue": False,
            "constructs_adapter": False,
        }


# --------------------------------------------------------------------------------------
# The two audited proofs
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class QueueFreeProof:
    """The scan result.  ``violations`` empty is the only state that means no queue."""

    package: str
    modules: tuple[str, ...]
    classes: tuple[str, ...]
    violations: tuple[str, ...]
    bridge_references: Mapping[str, tuple[str, ...]]

    def __post_init__(self) -> None:
        if not self.modules:
            raise ValueError("a scan that read no module proves nothing")

    @property
    def no_parallel_queue(self) -> bool:
        return not self.violations

    def to_public_dict(self) -> dict[str, object]:
        return {
            "package": self.package,
            "modules": list(self.modules),
            "classes": list(self.classes),
            "violations": list(self.violations),
            "bridge_references": {
                key: list(value) for key, value in sorted(self.bridge_references.items())
            },
            "no_parallel_queue": self.no_parallel_queue,
        }


def _scan_module(path: Path) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Returns (class names, violations, bridge-reference lines)."""
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    classes: list[str] = []
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            classes.append(node.name)
            for base in node.bases:
                name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
                if name in FORBIDDEN_BASE_NAMES:
                    violations.append(
                        f"{path.name}:{node.lineno} class {node.name} inherits {name}"
                    )
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                    member.name in FORBIDDEN_IDENTIFIERS
                ):
                    violations.append(
                        f"{path.name}:{member.lineno} method {node.name}.{member.name} "
                        "is queue-shaped"
                    )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in FORBIDDEN_IDENTIFIERS:
                violations.append(
                    f"{path.name}:{node.lineno} def {node.name} is queue-shaped"
                )
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in FORBIDDEN_IMPORT_ROOTS:
                    violations.append(
                        f"{path.name}:{node.lineno} imports {alias.name}, a "
                        "queue/thread/subprocess module"
                    )
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root in FORBIDDEN_IMPORT_ROOTS:
                violations.append(
                    f"{path.name}:{node.lineno} imports from {node.module}, a "
                    "queue/thread/subprocess module"
                )
            for alias in node.names:
                if alias.name in FORBIDDEN_IDENTIFIERS:
                    violations.append(
                        f"{path.name}:{node.lineno} imports {alias.name}, a queue-shaped name"
                    )
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_IDENTIFIERS:
            violations.append(
                f"{path.name}:{node.lineno} references {node.id}, a queue-shaped symbol"
            )
        elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_IDENTIFIERS:
            violations.append(
                f"{path.name}:{node.lineno} calls .{node.attr}, a queue-shaped operation"
            )
    references = tuple(
        f"{path.name}:{number} {line.strip()}"
        for number, line in enumerate(source.splitlines(), start=1)
        if "factory_adapter" in line or "FactoryAdapter" in line
    )
    return tuple(classes), tuple(sorted(set(violations))), references


def assert_no_parallel_queue(
    *, package_dir: Path | str | None = None, modules: Sequence[str] | None = None
) -> QueueFreeProof:
    """Scan this lane's own sources for anything that would be a second queue."""
    directory = Path(package_dir) if package_dir is not None else Path(__file__).resolve().parent
    if not directory.is_dir():
        raise ValueError(f"{directory} is not a package directory to scan")
    paths = sorted(directory.glob("*.py"))
    if modules is not None:
        paths = [path for path in paths if path.name in {Path(name).name for name in modules}]
    if not paths:
        raise ValueError("the scan matched no module, which cannot prove anything")
    classes: list[str] = []
    violations: list[str] = []
    references: dict[str, tuple[str, ...]] = {}
    for path in paths:
        found_classes, found_violations, found_references = _scan_module(path)
        classes.extend(found_classes)
        violations.extend(found_violations)
        if found_references:
            references[path.name] = found_references
    return QueueFreeProof(
        package=directory.name,
        modules=tuple(path.name for path in paths),
        classes=tuple(sorted(set(classes))),
        violations=tuple(sorted(set(violations))),
        bridge_references=references,
    )


def assert_bridge_surface_reused(
    bridge_map: BridgeMap, *, wrapper: type = WindowsFactoryBridge
) -> tuple[str, ...]:
    """Every claimed entry point must exist in the real bridge, at a real line.

    Raises :class:`FactoryBoundaryViolation` on a surface the bridge does not have -- a
    wrapper around a method nobody wrote would otherwise read as a clean reuse.
    """
    found = {symbol.name: symbol for symbol in bridge_map.symbols if symbol.kind == "method"}
    missing = [name for name in EXPECTED_ENTRY_POINTS if name not in found]
    if missing:
        raise FactoryBoundaryViolation(
            f"{bridge_map.relpath} does not define {missing}; the lane may not claim reuse "
            "of an entry point that is not there"
        )
    wrapper_methods = {
        name for name in dir(wrapper) if not name.startswith("_") and callable(getattr(wrapper, name))
    }
    unmirrored = sorted(set(EXPECTED_ENTRY_POINTS) - wrapper_methods)
    if unmirrored:
        raise FactoryBoundaryViolation(
            f"{wrapper.__name__} does not forward {unmirrored}"
        )
    invented = sorted(
        wrapper_methods - set(EXPECTED_ENTRY_POINTS) - {"evidence"}
    )
    if invented:
        raise FactoryBoundaryViolation(
            f"{wrapper.__name__} exposes {invented}, which is not part of the reused "
            "bridge surface"
        )
    if not bridge_map.refusal_gate_lines:
        raise FactoryBoundaryViolation(
            f"{bridge_map.relpath} shows no {REFUSAL_GATE} gate; the map is stale or the "
            "refusal was removed, and either way this lane's claim needs re-reading"
        )
    return tuple(
        f"{bridge_map.relpath}:{found[name].line} {name}() -> {wrapper.__name__}.{name}()"
        for name in EXPECTED_ENTRY_POINTS
    )


def delegation_evidence(*, task: Mapping[str, object] | None = None) -> dict[str, object]:
    """Run the wrapper against a recording stub and show that nothing was reimplemented.

    The stub stands in for the real bridge, which cannot be constructed here without
    writing under a state root.  Each wrapper method must forward exactly once and return
    the delegate's own object, unchanged -- evidence of delegation, not of correctness.
    """
    payload = task if task is not None else {"id": "hz043", "request_sha256": "0" * 64}
    seen: list[tuple[str, tuple[object, ...]]] = []

    class _Stub:
        def prepare(self, task):  # noqa: ANN001
            seen.append(("prepare", (task,)))
            return {"stub": "draft"}

        def dispatch(self, draft):  # noqa: ANN001
            seen.append(("dispatch", (draft,)))
            return {"stub": "observation"}

        def observe(self, task_id, *, cancel_requested=False):  # noqa: ANN001
            seen.append(("observe", (task_id, cancel_requested)))
            return {"stub": "observed"}

        def execute(self, task):  # noqa: ANN001
            seen.append(("execute", (task,)))
            return {"stub": "executed"}

    bridge = WindowsFactoryBridge(_Stub())
    draft = bridge.prepare(payload)
    dispatched = bridge.dispatch(draft)
    observed = bridge.observe("hz043")
    executed = bridge.execute(payload)
    results = {
        "prepare": draft,
        "dispatch": dispatched,
        "observe": observed,
        "execute": executed,
    }
    return {
        "forwarded": [name for name, _args in seen],
        "forwarded_once_each": sorted(name for name, _ in seen) == sorted(
            ["dispatch", "execute", "observe", "prepare"]
        ),
        "results_are_delegate_objects": all(
            isinstance(value, dict) and value.get("stub") for value in results.values()
        ),
        "call_count": bridge.call_count,
        "wrapper_evidence": bridge.evidence(),
    }


def hz043_gate(
    bridge_map: BridgeMap,
    proof: QueueFreeProof,
    reuse_lines: Sequence[str],
    delegation: Mapping[str, object],
) -> dict[str, object]:
    """The post-condition of HZ-043, as data."""
    return {
        "requirement": "HZ-043",
        "bridge": bridge_map.relpath,
        "bridge_source_sha256": bridge_map.source_sha256,
        "entry_point_map": list(bridge_map.entry_point_map()),
        "refusal_gate": {
            "defines": dict(sorted(bridge_map.refusal_gate_lines.items())),
            "called_from": {
                key: list(value) for key, value in sorted(bridge_map.called_from.items())
            },
        },
        "lane_modules": list(proof.modules),
        "lane_classes": list(proof.classes),
        "parallel_queue_violations": list(proof.violations),
        "no_parallel_queue": proof.no_parallel_queue,
        "bridge_references": {
            key: list(value) for key, value in sorted(proof.bridge_references.items())
        },
        "delegation_forwarded_once_each": delegation.get("forwarded_once_each"),
        "delegation_results_are_delegate_objects": delegation.get(
            "results_are_delegate_objects"
        ),
        "reuse_lines": list(reuse_lines),
        "exit_status": 0
        if (
            proof.no_parallel_queue
            and delegation.get("forwarded_once_each") is True
            and delegation.get("results_are_delegate_objects") is True
        )
        else 1,
        "honesty_note": (
            "the canonical bridge refuses every entry point at _require_supported today "
            "(BLOCKED_SAFE); this lane demonstrates delegation to it and does not, and "
            "must not, make Factory dispatch work"
        ),
    }


def hz043_expected_entry_points() -> tuple[str, ...]:
    return EXPECTED_ENTRY_POINTS


__all__ = [
    "BRIDGE_RELPATH",
    "BRIDGE_STATE_ARTEFACTS",
    "BridgeMap",
    "BridgeSymbol",
    "BridgeUnreachable",
    "EXPECTED_ENTRY_POINTS",
    "FORBIDDEN_BASE_NAMES",
    "FORBIDDEN_IDENTIFIERS",
    "FORBIDDEN_IMPORT_ROOTS",
    "FactoryBoundaryViolation",
    "QueueFreeProof",
    "REFUSAL_EXCEPTION",
    "REFUSAL_GATE",
    "WindowsFactoryBridge",
    "assert_bridge_surface_reused",
    "assert_no_parallel_queue",
    "bridge_source_path",
    "delegation_evidence",
    "hz043_expected_entry_points",
    "hz043_gate",
    "inspect_factory_bridge",
    "repo_root",
]
