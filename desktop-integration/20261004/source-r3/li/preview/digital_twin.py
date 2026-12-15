"""HZ-070 clause 1 — the optional digital-twin preview: *predicted* effects, never proof.

ARCHITECTURE.md §5.1:

    "The optional digital-twin preview computes predicted filesystem, package, service and
    configuration changes using adapter-specific models. A preview is evidence about a plan,
    not proof of the later effect. Postcondition observation and the receipt remain
    mandatory."

Four rules, each enforced here and each with a discriminating negative control in
``tests/hz/test_preview_recovery.py``:

1. **Labelled, and un-shapeable into a receipt.**  Every :class:`Preview` carries
   :data:`PREDICTED`, and :class:`Preview` holds no field name that
   :class:`li.hz.receipt.ActionReceipt` reads.  The refusal is structural:
   :meth:`Preview.__post_init__` rejects receipt-shaped field names, outcome-shaped labels,
   and any class -- including a subclass -- that grows an effect-producing method
   (:func:`_assert_no_effect_surface`).  This module additionally performs **no import of
   the receipt vocabulary**; :data:`OUTCOME_WORDS` is spelled out in literals so that the
   guard covers ``VerificationOutcome`` without touching it.  A test asserts
   ``OUTCOME_WORDS == set(VERIFICATION_OUTCOMES)`` from the other side, so the literal list
   cannot silently fall behind the contract.
2. **Never widens authority.**  Scope is decided by the *same* helper the broker path uses
   (:func:`li.intent.shell.granted_root`), and a prediction naming a target the plan did not
   declare is dropped into :attr:`Preview.rejected_predictions` with a ``DENIED`` fault --
   it never reaches :attr:`Preview.changes`.  Predicted reversibility is clamped against the
   step's own declaration (:func:`clamp_reversibility`), so a confident model cannot make a
   plan look safer than the plan said it was.
3. **Never mutates.**  Models receive a :class:`ReadOnlyTwin`, which exposes observation
   only (``observe``/``read_bytes``/``granted_root``).  There is no write method to call, and
   the property is proved from the other side by digesting a real ``tmp_path`` tree with
   :func:`li.image.chain.digest_tree` before and after a full preview.
4. **Optional, and its absence is reported.**  With no model bound, :func:`preview_plan`
   returns a :class:`Preview` with ``availability``
   :attr:`li.hz.availability.AvailabilityState.NOT_CHECKED` (a member of
   :data:`~li.hz.availability.NON_SUCCESS_STATES`) and an empty change set *labelled*
   :data:`NOT_PREDICTED`.  :func:`preview_absence` is the copy that says so.  The plan is
   returned untouched, so the existing broker path runs it unchanged.

Predicted entries are shaped for ``li/intent/shell.py``'s existing §5.2 concrete-preview
gate (:func:`li.intent.shell._has_preview` -- a ``sha256:`` digest, the step's exact target,
a non-empty ``changes`` list, keyed by ``step_id`` under ``"previews"``).  That is the reuse:
a preview opens a gate that already exists instead of adding a second authority check.
:data:`PREVIEW_BOUNDARY` follows ``li/image/chain.py``'s :data:`ARTIFACT_AXIS` idiom for
"what this cannot speak to".

Stdlib only; Python 3.10 and 3.12.  No writes, no network, no model, no clock.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from li.baseline.rollback import digest_of_file
from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState, CapabilityFault
from li.hz.plan import EffectClass, Plan, PlanStep, Reversibility
from li.hz.policy import Authority
from li.hz.values import canonical_digest

__all__ = [
    "CHANGED_FACETS",
    "ChangeFacet",
    "ChangeKind",
    "ChangeOperation",
    "DETERMINISTIC_TWIN",
    "DeterministicPreviewModel",
    "MODEL_NOT_BOUND",
    "NOT_PREDICTED",
    "OUTCOME_WORDS",
    "PREDICTED",
    "PREVIEW_BOUNDARY",
    "PREVIEW_ENTRY_KEYS",
    "PREVIEW_REJECTION_CODES",
    "PREVIEW_SCHEMA",
    "PredictedChange",
    "Preview",
    "PreviewContractViolation",
    "PreviewModel",
    "RejectedPrediction",
    "TwinObservation",
    "authority_verdicts",
    "clamp_reversibility",
    "preview_absence",
    "preview_plan",
    "validate_predictions",
]

#: The §5.1 label.  The only verdict a preview may carry, and deliberately not a member of
#: ``li.hz.receipt.VERIFICATION_OUTCOMES``.
PREDICTED = "predicted"

#: Spelled out rather than imported: this module must hold no path to a verification
#: outcome.  A test pins this literal list against the real contract vocabulary.
OUTCOME_WORDS: frozenset[str] = frozenset({"PASS", "FAIL", "PARTIAL", "UNCERTAIN", "UNVERIFIED"})

PREVIEW_SCHEMA = "herizon.digital-twin-preview/v1"

#: :attr:`Preview.model_id` when the caller bound no model.  Distinct from ``""`` so a
#: missing model cannot be confused with a model that predicted nothing.
MODEL_NOT_BOUND = "NOT_BOUND"

#: What an empty change set means.  Never "no changes".
NOT_PREDICTED = "NOT_PREDICTED"

#: The four facets §5.1 names, in reporting order.
CHANGED_FACETS: tuple[str, ...] = ("filesystem", "package", "service", "configuration")

#: The keys a preview entry may expose.  ``li/intent/shell.py`` reads exactly these three.
PREVIEW_ENTRY_KEYS: frozenset[str] = frozenset({"digest", "target", "changes"})

#: Field names that belong to a receipt.  A preview holding one of these is one assignment
#: away from being consumed as post-effect evidence.
RECEIPT_ONLY_FIELDS: frozenset[str] = frozenset(
    {
        "schema_version",
        "verification",
        "effect_state",
        "observation_refs",
        "request_digest",
        "action_id",
        "task_id",
        "undo_ref",
        "reconciliation_ref",
        "verifier",
        "error",
    }
)

#: Field names that would make a preview an authority carrier.
GRANTISH_FIELDS: frozenset[str] = frozenset(
    {"authority", "capabilities", "allowed_roots", "granted", "privilege", "scope", "allowed"}
)

#: Method-name fragments that would turn a preview object into an effect object.
EFFECT_SURFACE_TOKENS: tuple[str, ...] = (
    "receipt",
    "verify",
    "verification",
    "commit",
    "apply",
    "execute",
    "dispatch",
    "effect",
    "consume",
    "promote",
    "pass",
    "write",
    "mutate",
)

#: What a preview cannot speak to, in :mod:`li.image.chain`'s :data:`ARTIFACT_AXIS` idiom.
#: Carried in every public dict so a report cannot drop it.
PREVIEW_BOUNDARY: Mapping[str, str] = {
    "state": AvailabilityState.NOT_CHECKED.value,
    "reason": (
        "a preview is evidence about a plan, not proof of the later effect: it cannot say "
        "whether the effect happened, whether the target still matches, or whether an "
        "adapter's own side effects completed. Postcondition observation and the receipt "
        "remain mandatory (ARCHITECTURE §5.1)."
    ),
}

PREVIEW_REJECTION_CODES: frozenset[str] = frozenset(
    {
        "HZ_PREVIEW_TARGET_NOT_DECLARED",
        "HZ_PREVIEW_STEP_UNKNOWN",
        "HZ_PREVIEW_ITEM_MALFORMED",
    }
)

_STEP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_DETAIL_BOUND = 240
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class PreviewContractViolation(ValueError):
    """A preview that would break one of the four §5.1 rules cannot be built."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class ChangeFacet(str, Enum):
    """The §5.1 facets.  A prediction outside this set is not reportable."""

    FILESYSTEM = "filesystem"
    PACKAGE = "package"
    SERVICE = "service"
    CONFIGURATION = "configuration"


#: §5.1 names the four "kinds"; keep one alias so a reader searching for "kind" finds it.
ChangeKind = ChangeFacet


class ChangeOperation(str, Enum):
    """Bounded verbs.  A model may not invent one, and none is a command line."""

    READ = "read"
    CREATE = "create"
    MODIFY = "modify"
    REPLACE = "replace"
    DELETE = "delete"
    INSTALL = "install"
    UPGRADE = "upgrade"
    REMOVE_PACKAGE = "remove_package"
    START = "start"
    STOP = "stop"
    RESTART = "restart"
    ENABLE = "enable"
    DISABLE = "disable"
    WRITE_CONFIG = "write_config"


#: Everything but a read changes something outside the process.
MUTATING_OPERATIONS: frozenset[str] = frozenset(
    o.value for o in ChangeOperation if o is not ChangeOperation.READ
)

#: How safe a reversibility claim is, safest first.  A prediction may never move up.
_REVERSIBILITY_RANK: dict[str, int] = {
    Reversibility.REVERSIBLE.value: 3,
    Reversibility.COMPENSABLE.value: 2,
    Reversibility.UNKNOWN.value: 1,
    Reversibility.IRREVERSIBLE.value: 0,
}


def clamp_reversibility(declared: Reversibility, predicted: Reversibility) -> Reversibility:
    """The less reversible of the two, so a model cannot make a plan look safer.

    A step declaring ``IRREVERSIBLE`` cannot be previewed as ``REVERSIBLE``; a step
    declaring ``UNKNOWN`` stays ``UNKNOWN`` however confident the model is.
    """
    if not isinstance(declared, Reversibility) or not isinstance(predicted, Reversibility):
        raise PreviewContractViolation("PREVIEW_REVERSIBILITY_TYPE", "both must be Reversibility")
    keep = min(_REVERSIBILITY_RANK[declared.value], _REVERSIBILITY_RANK[predicted.value])
    for name, rank in _REVERSIBILITY_RANK.items():
        if rank == keep:
            return Reversibility(name)
    raise AssertionError("unreachable: each rank maps back to one member")


def _refusal(
    code: str,
    reason: str,
    next_action: str,
    evidence: Sequence[str] = (),
    state: AvailabilityState = AvailabilityState.DENIED,
) -> CapabilityFault:
    """A refusal in the lane's shape.  Every code a preview emits is non-success.

    Scope violations come back ``DENIED`` (the plan did not declare that target); an absent or
    broken preview *model* comes back ``UNAVAILABLE``, because nothing was refused -- the
    optional component simply is not there (§13 keeps those two apart).
    """
    fault = CapabilityFault(
        state=state,
        capability="hz.preview.digital_twin",
        code=code,
        reason=reason[:400],
        owner="HEZ",
        next_action=next_action,
        message="The preview could not describe that change, so it is reported as unknown.",
        evidence_refs=tuple(str(item) for item in evidence)[:4],
    )
    if fault.state.value not in NON_SUCCESS_STATES:
        raise PreviewContractViolation("PREVIEW_FAULT_STATE", code)
    return fault


# --------------------------------------------------------------------------- #
# read-only observation
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class TwinObservation:
    """What the twin could see about one target.  Absence is a value, not a zero."""

    target: str
    observed: bool
    exists: bool = False
    digest: str = ""
    size_bytes: int = 0
    is_directory: bool = False
    reason: str = ""

    def __post_init__(self) -> None:
        if not str(self.target).strip():
            raise PreviewContractViolation("PREVIEW_TARGET_REQUIRED")
        if type(self.observed) is not bool or type(self.exists) is not bool:
            raise PreviewContractViolation("PREVIEW_OBSERVATION_TYPE")
        if self.observed and not self.exists and self.reason != "absent":
            raise PreviewContractViolation(
                "PREVIEW_OBSERVATION_INCOHERENT",
                "an observed target that is not there must be reported as absent",
            )
        if self.digest and not _DIGEST_RE.match(self.digest):
            raise PreviewContractViolation("PREVIEW_OBSERVATION_DIGEST", self.digest)

    @property
    def precondition_digest(self) -> str | None:
        """The digest a ``precondition_digest`` may be compared against, or ``None``.

        An unobserved target yields ``None`` rather than a made-up baseline.
        """
        return self.digest if (self.observed and self.exists and self.digest) else None

    def to_public_dict(self) -> dict[str, object]:
        return {
            "target": self.target,
            "observed": self.observed,
            "exists": self.exists,
            "digest": self.digest or NOT_PREDICTED,
            "size_bytes": self.size_bytes if self.exists else -1,
            "is_directory": self.is_directory,
            "reason": self.reason,
        }


class ReadOnlyTwin:
    """The only thing a preview model may touch.  It has no write method.

    Scope comes from the authority through :func:`li.intent.shell.granted_root` -- the same
    helper the broker path uses -- so the twin's "reachable" and the broker's "in scope"
    cannot drift, and a preview cannot gather evidence a step was not granted.
    """

    def __init__(self, *, authority: Authority | None = None) -> None:
        if authority is not None and not isinstance(authority, Authority):
            raise PreviewContractViolation(
                "PREVIEW_AUTHORITY_TYPE", "authority must be li.hz.policy.Authority"
            )
        self._authority = authority
        self._seen: dict[str, TwinObservation] = {}

    @property
    def authority_id(self) -> str:
        return "NOT_BOUND" if self._authority is None else self._authority.authority_id

    def granted_root(self, target: str) -> str | None:
        """The authority root covering ``target``; ``None`` when nothing covers it."""
        if self._authority is None:
            return None
        from li.intent.shell import granted_root  # local import: no cycle, one source

        return granted_root(target, self._authority)

    def _path_for(self, target: str) -> Path | None:
        """The filesystem path a target names, or ``None`` when it names something else."""
        text = target
        for scheme in ("registered-file://", "registered-document://", "file://", "root://"):
            if text.startswith(scheme):
                text = text[len(scheme) :]
                break
        else:
            if "://" in text:
                return None  # package://, service://, config:// are not paths
        try:
            candidate = Path(text)
        except (TypeError, ValueError):
            return None
        if len(text) > 1 and text[1] == ":":
            return candidate
        # A leading "/" is a filesystem target whether or not *this* host can resolve it:
        # deciding otherwise here would let the host's path dialect pre-empt the scope rule,
        # and "outside the granted root" is the answer the operator needs.
        if text.startswith("/") or text.startswith("\\\\"):
            return candidate
        return candidate if candidate.is_absolute() else None

    def observe(self, target: str) -> TwinObservation:
        """Read-only observation of one declared target, memoised per instance."""
        cached = self._seen.get(target)
        if cached is not None:
            return cached
        seen = self._observe_now(target)
        self._seen[target] = seen
        return seen

    def _observe_now(self, target: str) -> TwinObservation:
        path = self._path_for(target)
        if path is None:
            return TwinObservation(target=target, observed=False, reason="not-a-filesystem-target")
        if self._authority is None:
            return TwinObservation(target=target, observed=False, reason="no-authority-bound")
        if self.granted_root(target) is None:
            return TwinObservation(target=target, observed=False, reason="outside-granted-root")
        try:
            is_dir = path.is_dir()
            is_file = path.is_file()
        except OSError as exc:
            return TwinObservation(
                target=target, observed=False, reason=f"stat-failed:{type(exc).__name__}"
            )
        if not (is_dir or is_file):
            return TwinObservation(target=target, observed=True, exists=False, reason="absent")
        if is_dir:
            return TwinObservation(
                target=target, observed=True, exists=True, is_directory=True, reason="directory"
            )
        return TwinObservation(
            target=target,
            observed=True,
            exists=True,
            digest=digest_of_file(path),
            size_bytes=path.stat().st_size,
            reason="file",
        )

    def read_bytes(self, target: str, *, limit: int = 4096) -> bytes:
        """Up to ``limit`` bytes of an in-scope file, else ``b""``.  Opens read-only."""
        observation = self.observe(target)
        if not (observation.observed and observation.exists and not observation.is_directory):
            return b""
        path = self._path_for(target)
        if path is None:
            return b""
        with path.open("rb") as stream:
            return stream.read(min(int(limit), 1 << 20))

    def observations(self) -> tuple[TwinObservation, ...]:
        return tuple(self._seen[key] for key in sorted(self._seen))


def authority_verdicts(plan: Plan, authority: Authority) -> dict[str, str]:
    """The authority's per-step verdict, as strings a test can snapshot and diff.

    Only reads :class:`~li.hz.policy.Authority`.  Snapshotting this before and after a
    preview -- and after a deliberately rogue model -- is how "a preview never widens
    authority" is measured rather than asserted.
    """
    verdicts: dict[str, str] = {}
    for step in plan.steps:
        fault = authority.covers(step)
        verdicts[step.step_id] = "COVERED" if fault is None else fault.code
    return verdicts


# --------------------------------------------------------------------------- #
# predictions
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class PredictedChange:
    """One predicted change: which target, which kind, how reversible."""

    step_id: str
    target: str
    kind: ChangeFacet
    operation: ChangeOperation
    reversibility: Reversibility
    mutates: bool
    observed: bool
    precondition_digest: str | None = None
    detail: str = ""

    def __post_init__(self) -> None:
        if not _STEP_ID_RE.match(str(self.step_id)):
            raise PreviewContractViolation("PREVIEW_STEP_ID", str(self.step_id))
        if not str(self.target).strip():
            raise PreviewContractViolation("PREVIEW_TARGET_REQUIRED")
        if not isinstance(self.kind, ChangeFacet):
            raise PreviewContractViolation("PREVIEW_FACET_TYPE", repr(self.kind))
        if not isinstance(self.operation, ChangeOperation):
            raise PreviewContractViolation("PREVIEW_OPERATION_TYPE", repr(self.operation))
        if not isinstance(self.reversibility, Reversibility):
            raise PreviewContractViolation("PREVIEW_REVERSIBILITY_TYPE")
        for name in ("mutates", "observed"):
            if type(getattr(self, name)) is not bool:
                raise PreviewContractViolation("PREVIEW_FLAG_TYPE", name)
        if self.mutates != (self.operation.value in MUTATING_OPERATIONS):
            raise PreviewContractViolation(
                "PREVIEW_MUTATION_INCOHERENT",
                f"{self.operation.value} cannot be reported with mutates={self.mutates}",
            )
        if self.precondition_digest and not _DIGEST_RE.match(self.precondition_digest):
            raise PreviewContractViolation("PREVIEW_PRECONDITION_DIGEST", self.precondition_digest or "")
        if len(self.detail) > _DETAIL_BOUND:
            raise PreviewContractViolation("PREVIEW_DETAIL_BOUND")
        stray = set(vars(self)) & (RECEIPT_ONLY_FIELDS | GRANTISH_FIELDS)
        if stray:
            raise PreviewContractViolation("PREVIEW_FORBIDDEN_FIELD", ",".join(sorted(stray)))

    def to_public_dict(self) -> dict[str, object]:
        return {
            "step_id": self.step_id,
            "target": self.target,
            "kind": self.kind.value,
            "operation": self.operation.value,
            "reversibility": self.reversibility.value,
            "mutates": self.mutates,
            "observed": self.observed,
            "precondition_digest": self.precondition_digest or NOT_PREDICTED,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class RejectedPrediction:
    """A model's claim that was dropped, and the rule that dropped it."""

    step_id: str
    target: str
    code: str
    reason: str

    def __post_init__(self) -> None:
        if self.code not in PREVIEW_REJECTION_CODES:
            raise PreviewContractViolation(
                "PREVIEW_REJECTION_CODE", f"{self.code!r} is not a named rejection rule"
            )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "step_id": self.step_id,
            "target": self.target,
            "code": self.code,
            "reason": self.reason,
        }


def _within_declared(declared: str, candidate: str) -> bool:
    """``candidate`` is the declared target, or something below it.

    A package step naming ``package://herizon-core`` may predict a change on that
    reference; a filesystem step naming a directory may predict a change below it.  An
    unrelated absolute path claimed by a model would be the preview widening the plan's own
    scope, which §4.1 forbids.
    """
    if candidate == declared:
        return True
    base, sep, rest = declared.partition("://")
    root = f"{base}/{rest}" if sep else declared
    root = root.rstrip("/\\")
    for joiner in ("/", "\\"):
        if candidate.startswith(root + joiner):
            return True
    return False


# --------------------------------------------------------------------------- #
# the adapter-specific model
# --------------------------------------------------------------------------- #

_PREDICTION_KEYS: frozenset[str] = frozenset(
    {"step_id", "target", "kind", "operation", "reversibility", "observed", "detail"}
)


@dataclass(frozen=True)
class PreviewModel:
    """Wraps a plain ``predict(step, twin)`` callable as a named model."""

    model_id: str
    predictor: Callable[[PlanStep, ReadOnlyTwin], Iterable[object]]

    def __post_init__(self) -> None:
        if not str(self.model_id).strip():
            raise PreviewContractViolation("PREVIEW_MODEL_ID_REQUIRED")
        if not callable(self.predictor):
            raise PreviewContractViolation("PREVIEW_MODEL_NOT_CALLABLE", self.model_id)

    def predict(self, step: PlanStep, twin: ReadOnlyTwin) -> Iterable[object]:
        return self.predictor(step, twin)


_FACET_BY_SCHEME: tuple[tuple[str, ChangeFacet], ...] = (
    ("package://", ChangeFacet.PACKAGE),
    ("pkg://", ChangeFacet.PACKAGE),
    ("service://", ChangeFacet.SERVICE),
    ("systemd://", ChangeFacet.SERVICE),
    ("config://", ChangeFacet.CONFIGURATION),
    ("settings://", ChangeFacet.CONFIGURATION),
    ("registered-file://", ChangeFacet.FILESYSTEM),
    ("registered-document://", ChangeFacet.FILESYSTEM),
    ("file://", ChangeFacet.FILESYSTEM),
)

_FACET_BY_CAPABILITY: tuple[tuple[str, ChangeFacet], ...] = (
    ("packages.", ChangeFacet.PACKAGE),
    ("apt.", ChangeFacet.PACKAGE),
    ("dnf.", ChangeFacet.PACKAGE),
    ("flatpak.", ChangeFacet.PACKAGE),
    ("snap.", ChangeFacet.PACKAGE),
    ("pip.", ChangeFacet.PACKAGE),
    ("services.", ChangeFacet.SERVICE),
    ("systemctl.", ChangeFacet.SERVICE),
    ("system.", ChangeFacet.SERVICE),
    ("config.", ChangeFacet.CONFIGURATION),
    ("settings.", ChangeFacet.CONFIGURATION),
    ("preferences.", ChangeFacet.CONFIGURATION),
)

#: So a ``files.write`` onto ``*.conf`` is reported under the configuration facet.
CONFIG_SUFFIXES: tuple[str, ...] = (".json", ".conf", ".ini", ".toml", ".yaml", ".yml", ".env")

_OPERATION_BY_VERB: Mapping[str, ChangeOperation] = {
    "open": ChangeOperation.READ,
    "read": ChangeOperation.READ,
    "show": ChangeOperation.READ,
    "list": ChangeOperation.READ,
    "write": ChangeOperation.MODIFY,
    "edit": ChangeOperation.MODIFY,
    "save": ChangeOperation.MODIFY,
    "create": ChangeOperation.CREATE,
    "add": ChangeOperation.CREATE,
    "replace": ChangeOperation.REPLACE,
    "copy": ChangeOperation.CREATE,
    "delete": ChangeOperation.DELETE,
    "remove": ChangeOperation.DELETE,
    "install": ChangeOperation.INSTALL,
    "upgrade": ChangeOperation.UPGRADE,
    "update": ChangeOperation.UPGRADE,
    "uninstall": ChangeOperation.REMOVE_PACKAGE,
    "start": ChangeOperation.START,
    "stop": ChangeOperation.STOP,
    "restart": ChangeOperation.RESTART,
    "enable": ChangeOperation.ENABLE,
    "disable": ChangeOperation.DISABLE,
}

_DEFAULT_OPERATION_BY_EFFECT: Mapping[str, ChangeOperation] = {
    EffectClass.NONE.value: ChangeOperation.READ,
    EffectClass.READ.value: ChangeOperation.READ,
    EffectClass.LOCAL_WRITE.value: ChangeOperation.MODIFY,
    EffectClass.PROCESS.value: ChangeOperation.RESTART,
    EffectClass.EXTERNAL.value: ChangeOperation.UPGRADE,
}


class DeterministicPreviewModel:
    """The default adapter-specific model: pure, clock-free, one prediction per facet.

    It reads only the plan's declared fields and the twin's observation, so the same plan
    yields the same preview digest on every platform and in every run.
    """

    model_id = "digital-twin/deterministic-v1"

    def facet_for(self, step: PlanStep) -> ChangeFacet:
        """Which of §5.1's four facets a step lands in.  Target first, then capability."""
        for prefix, facet in _FACET_BY_SCHEME:
            if step.target.startswith(prefix):
                return facet
        capability = step.capability.lower()
        for prefix, facet in _FACET_BY_CAPABILITY:
            if capability.startswith(prefix):
                return facet
        if "://" not in step.target and any(step.target.lower().endswith(s) for s in CONFIG_SUFFIXES):
            return ChangeFacet.CONFIGURATION
        return ChangeFacet.FILESYSTEM

    def operation_for(self, step: PlanStep, facet: ChangeFacet) -> ChangeOperation:
        """A declared argument wins, then the capability verb, then the effect class.

        Only values already in :class:`ChangeOperation` may be read out of ``arguments``:
        free text in a plan argument cannot become a new verb here.
        """
        declared = str(step.arguments.get("operation", "")).strip().lower()
        verb = _OPERATION_BY_VERB.get(declared) or _OPERATION_BY_VERB.get(
            step.capability.rsplit(".", 1)[-1].lower()
        )
        if verb is None:
            verb = _DEFAULT_OPERATION_BY_EFFECT[step.effect.value]
        if facet is ChangeFacet.CONFIGURATION and verb in (
            ChangeOperation.MODIFY,
            ChangeOperation.CREATE,
            ChangeOperation.REPLACE,
        ):
            return ChangeOperation.WRITE_CONFIG
        if facet is ChangeFacet.PACKAGE and verb is ChangeOperation.MODIFY:
            return ChangeOperation.UPGRADE
        return verb

    def predict(self, step: PlanStep, twin: ReadOnlyTwin) -> tuple[PredictedChange, ...]:
        primary = self.facet_for(step)
        observation = twin.observe(step.target)
        rows = [self._change(step, primary, self.operation_for(step, primary), observation, "declared target")]
        if primary is ChangeFacet.PACKAGE:
            # An install really does touch all four facets.  Each prediction stays bound to
            # the *declared* target, so naming more facets adds no scope.
            if step.arguments.get("writes_config"):
                rows.append(
                    self._change(
                        step,
                        ChangeFacet.CONFIGURATION,
                        ChangeOperation.WRITE_CONFIG,
                        observation,
                        "declared side effect",
                    )
                )
            if step.arguments.get("restart_service"):
                rows.append(
                    self._change(
                        step, ChangeFacet.SERVICE, ChangeOperation.RESTART, observation, "declared side effect"
                    )
                )
            rows.append(
                self._change(
                    step, ChangeFacet.FILESYSTEM, ChangeOperation.MODIFY, observation, "package payload tree"
                )
            )
        return tuple(rows)

    def _change(
        self,
        step: PlanStep,
        facet: ChangeFacet,
        operation: ChangeOperation,
        observation: TwinObservation,
        detail: str,
    ) -> PredictedChange:
        mutates = operation.value in MUTATING_OPERATIONS
        return PredictedChange(
            step_id=step.step_id,
            target=step.target,
            kind=facet,
            operation=operation,
            reversibility=clamp_reversibility(step.reversibility, Reversibility.REVERSIBLE),
            mutates=mutates,
            observed=observation.observed,
            precondition_digest=observation.precondition_digest if mutates else None,
            detail=f"{detail}; effect={step.effect.value}; facet={facet.value}"[:_DETAIL_BOUND],
        )


#: The model a caller binds when they want a prediction rather than an absence report.
DETERMINISTIC_TWIN = PreviewModel(
    model_id=DeterministicPreviewModel.model_id,
    predictor=DeterministicPreviewModel().predict,
)


# --------------------------------------------------------------------------- #
# the preview
# --------------------------------------------------------------------------- #


def _assert_no_effect_surface(cls: type) -> None:
    """Refuse a ``Preview`` class that grew a way to produce or consume an effect.

    The code-level half of "there is no code path from a preview object to
    ``VerificationOutcome.PASS``": this module never imports the receipt vocabulary, and a
    preview object cannot be asked to verify, commit, apply, dispatch or hand out a receipt
    -- a subclass that adds such a method is refused at construction time.
    """
    for name in dir(cls):
        if name.startswith("_"):
            continue
        lowered = name.lower()
        if any(token in lowered for token in EFFECT_SURFACE_TOKENS):
            raise PreviewContractViolation(
                "PREVIEW_EFFECT_SURFACE",
                f"{cls.__name__}.{name} would give a preview an effect path; a preview is "
                "evidence about a plan only",
            )


@dataclass(frozen=True)
class Preview:
    """A labelled prediction set.  See the module docstring for the four rules."""

    plan_id: str
    request_id: str
    label: str
    model_id: str
    availability: AvailabilityState
    changes: tuple[PredictedChange, ...] = ()
    entries: Mapping[str, Mapping[str, object]] = field(default_factory=dict)
    faults: tuple[CapabilityFault, ...] = ()
    rejected_predictions: tuple[RejectedPrediction, ...] = ()
    observations: tuple[TwinObservation, ...] = ()
    boundary: Mapping[str, str] = field(default_factory=lambda: PREVIEW_BOUNDARY)

    def __post_init__(self) -> None:
        _assert_no_effect_surface(type(self))
        if self.label != PREDICTED:
            raise PreviewContractViolation(
                "PREVIEW_LABEL", f"a preview must be labelled {PREDICTED!r}, got {self.label!r}"
            )
        if self.label in OUTCOME_WORDS:
            raise PreviewContractViolation("PREVIEW_LABEL_IS_OUTCOME", self.label)
        stray = set(vars(self)) & (RECEIPT_ONLY_FIELDS | GRANTISH_FIELDS)
        if stray:
            raise PreviewContractViolation("PREVIEW_FORBIDDEN_FIELD", ",".join(sorted(stray)))
        if not isinstance(self.availability, AvailabilityState):
            raise PreviewContractViolation("PREVIEW_AVAILABILITY_TYPE")
        if not isinstance(self.changes, tuple) or any(
            not isinstance(change, PredictedChange) for change in self.changes
        ):
            raise PreviewContractViolation("PREVIEW_CHANGES_TYPE")
        if type(self.entries) is not dict:
            raise PreviewContractViolation("PREVIEW_ENTRIES_TYPE", "entries must be a plain dict")
        targets = {step_id: change.target for step_id, change in self._changes_by_step().items()}
        for step_id, entry in self.entries.items():
            if not _STEP_ID_RE.match(str(step_id)):
                raise PreviewContractViolation("PREVIEW_ENTRY_KEY", str(step_id))
            if not isinstance(entry, Mapping):
                raise PreviewContractViolation("PREVIEW_ENTRY_TYPE", step_id)
            if set(entry) != PREVIEW_ENTRY_KEYS:
                raise PreviewContractViolation(
                    "PREVIEW_ENTRY_KEYS", f"{step_id}: {sorted(set(entry) ^ PREVIEW_ENTRY_KEYS)}"
                )
            if not _DIGEST_RE.match(str(entry.get("digest"))):
                raise PreviewContractViolation("PREVIEW_ENTRY_DIGEST", step_id)
            if entry.get("target") != targets.get(step_id):
                raise PreviewContractViolation(
                    "PREVIEW_ENTRY_TARGET", f"{step_id}: entry target differs from the predicted target"
                )
            rows = entry.get("changes")
            if not isinstance(rows, list) or not rows:
                raise PreviewContractViolation("PREVIEW_ENTRY_EMPTY", step_id)
            for row in rows:
                if isinstance(row, Mapping) and row.get("target") != entry.get("target"):
                    raise PreviewContractViolation("PREVIEW_ENTRY_ROW_TARGET", step_id)
        if not isinstance(self.boundary, Mapping) or self.boundary.get("state") != AvailabilityState.NOT_CHECKED.value:
            raise PreviewContractViolation("PREVIEW_BOUNDARY", "a preview must carry its own limit")
        if self.model_id == MODEL_NOT_BOUND:
            if self.availability is not AvailabilityState.NOT_CHECKED or self.changes or self.entries:
                raise PreviewContractViolation(
                    "PREVIEW_ABSENT_MODEL", "no model bound cannot yield predictions or a success state"
                )
        elif not self.changes and self.availability not in (
            AvailabilityState.NOT_CHECKED,
            AvailabilityState.UNAVAILABLE,
        ):
            raise PreviewContractViolation(
                "PREVIEW_EMPTY_AS_SUCCESS",
                "an empty change set is unknown, not available: " + NOT_PREDICTED,
            )
        for fault in self.faults:
            if not isinstance(fault, CapabilityFault):
                raise PreviewContractViolation("PREVIEW_FAULT_TYPE")
            if fault.state.value not in NON_SUCCESS_STATES:
                raise PreviewContractViolation(
                    "PREVIEW_FAULT_STATE", f"a preview may report only refusals, not {fault.state.value}"
                )

    def _changes_by_step(self) -> dict[str, PredictedChange]:
        first: dict[str, PredictedChange] = {}
        for change in self.changes:
            first.setdefault(change.step_id, change)
        return first

    # -- what a caller may do with it --------------------------------------- #
    @property
    def preview_schema(self) -> str:
        """A string marker, deliberately not an integer ``schema_version`` field.

        ``ActionReceipt`` binds ``schema_version`` into its digest; holding that name here
        would put a preview one attribute away from looking like one.
        """
        return PREVIEW_SCHEMA

    @property
    def predicted(self) -> bool:
        """True when at least one change was predicted.  Not a success verdict."""
        return bool(self.changes)

    @property
    def model_bound(self) -> bool:
        return self.model_id != MODEL_NOT_BOUND

    @property
    def facets(self) -> tuple[str, ...]:
        present = {change.kind.value for change in self.changes}
        return tuple(facet for facet in CHANGED_FACETS if facet in present)

    @property
    def mutating_facets(self) -> tuple[str, ...]:
        present = {change.kind.value for change in self.changes if change.mutates}
        return tuple(facet for facet in CHANGED_FACETS if facet in present)

    @property
    def preview_digest(self) -> str:
        return canonical_digest(self._digest_payload())

    def _digest_payload(self) -> dict[str, object]:
        return {
            "preview_schema": PREVIEW_SCHEMA,
            "label": PREDICTED,
            "plan_id": self.plan_id,
            "request_id": self.request_id,
            "model_id": self.model_id,
            "availability": self.availability.value,
            "changes": [change.to_public_dict() for change in self.changes],
            "rejected": [row.to_public_dict() for row in self.rejected_predictions],
        }

    def to_plan_field(self) -> dict[str, object]:
        """The value to bind to :attr:`li.hz.plan.Plan.digital_twin`.

        Shaped for ``li/intent/shell.py``'s §5.2 gate.  When nothing was predicted the
        ``previews`` map is empty, so a bound-but-silent model still cannot open the
        consequential gate: absence stays absence.
        """
        return {
            "label": PREDICTED,
            "model_id": self.model_id,
            "availability": self.availability.value,
            "preview_digest": self.preview_digest,
            "previews": {key: dict(self.entries[key]) for key in sorted(self.entries)},
        }

    def to_public_dict(self) -> dict[str, object]:
        return {
            "preview_schema": PREVIEW_SCHEMA,
            "evidence_class": PREDICTED,
            "label": PREDICTED,
            "receipt_eligible": False,
            "plan_id": self.plan_id,
            "request_id": self.request_id,
            "model_id": self.model_id,
            "model_bound": self.model_bound,
            "availability": self.availability.value,
            "change_count": len(self.changes),
            "mutating_change_count": sum(1 for change in self.changes if change.mutates),
            "facets": list(self.facets),
            "mutating_facets": list(self.mutating_facets),
            "changes": [change.to_public_dict() for change in self.changes],
            "previews": {key: dict(self.entries[key]) for key in sorted(self.entries)},
            "rejected_predictions": [row.to_public_dict() for row in self.rejected_predictions],
            "faults": [fault.to_public_dict() for fault in self.faults],
            "observations": [observation.to_public_dict() for observation in self.observations],
            "boundary": dict(self.boundary),
            "preview_digest": self.preview_digest,
        }

    def render(self) -> str:
        """Bounded operator copy.  Automation must read :meth:`to_public_dict`."""
        if not self.model_bound:
            return preview_absence(self)
        lines = [
            f"preview ({PREDICTED}, {self.model_id}) for plan {self.plan_id}: "
            f"{len(self.changes)} predicted change(s), availability={self.availability.value}"
        ]
        for change in self.changes:
            lines.append(
                f"  {change.kind.value:<14} {change.operation.value:<14} "
                f"{change.reversibility.value:<12} {change.target}"
            )
        for row in self.rejected_predictions:
            lines.append(f"  dropped {row.code}: {row.target}")
        lines.append(f"  not proof of the later effect: {self.boundary['reason'][:120]}")
        return "\n".join(lines)


def preview_absence(preview: Preview) -> str:
    """The copy that reports an absent preview model.

    Required because the absence of a preview model must not read as "the plan changes
    nothing": one is unknown, the other is a claim, and only the first is true here.
    """
    return (
        f"preview {NOT_PREDICTED}: no digital-twin model is bound for plan "
        f"{preview.plan_id}, so nothing was predicted. That is not a statement that the "
        "plan has no effect; the plan still runs through the broker and its receipt is "
        "still the evidence."
    )


def _absent_model_preview(plan: Plan) -> Preview:
    return Preview(
        plan_id=plan.plan_id,
        request_id=plan.request_id,
        label=PREDICTED,
        model_id=MODEL_NOT_BOUND,
        availability=AvailabilityState.NOT_CHECKED,
        changes=(),
        entries={},
        faults=(
            _refusal(
                "HZ_PREVIEW_MODEL_NOT_BOUND",
                "no digital-twin model was bound, so no effect set could be predicted; the "
                "plan is unaffected and remains executable through the broker",
                "preview.bind_model",
                (plan.plan_id,),
                state=AvailabilityState.UNAVAILABLE,
            ),
        ),
    )


def _coerce(item: object) -> "PredictedChange|RejectedPrediction":
    if isinstance(item, PredictedChange):
        return item
    if isinstance(item, Mapping):
        keys = set(item)
        if not keys <= _PREDICTION_KEYS:
            return RejectedPrediction(
                step_id=str(item.get("step_id", "")),
                target=str(item.get("target", "")),
                code="HZ_PREVIEW_ITEM_MALFORMED",
                reason=f"a predicted change may name only {sorted(_PREDICTION_KEYS)}, got {sorted(keys)}",
            )
        try:
            operation = ChangeOperation(str(item["operation"]))
            return PredictedChange(
                step_id=str(item["step_id"]),
                target=str(item["target"]),
                kind=ChangeFacet(str(item["kind"])),
                operation=operation,
                reversibility=Reversibility(str(item["reversibility"])),
                mutates=operation.value in MUTATING_OPERATIONS,
                observed=bool(item.get("observed", False)),
                detail=str(item.get("detail", "")),
            )
        except (KeyError, ValueError, PreviewContractViolation) as exc:
            return RejectedPrediction(
                step_id=str(item.get("step_id", "")),
                target=str(item.get("target", "")),
                code="HZ_PREVIEW_ITEM_MALFORMED",
                reason=f"predicted item is unusable: {exc}",
            )
    return RejectedPrediction(
        step_id="",
        target=str(item)[:120],
        code="HZ_PREVIEW_ITEM_MALFORMED",
        reason="a prediction must be a PredictedChange or a mapping",
    )


def validate_predictions(
    plan: Plan, predictions: Iterable[object]
) -> tuple[tuple[PredictedChange, ...], tuple[RejectedPrediction, ...]]:
    """Filter a model's output against the plan's declared scope.

    Public so a test (and any future adapter-specific model) can assert the dropping rule
    directly.  Three refusals: a prediction for a step the plan does not contain, a target
    the plan did not declare, and a malformed item.  Reversibility is clamped on the way in.
    """
    by_step = {step.step_id: step for step in plan.steps}
    accepted: list[PredictedChange] = []
    dropped: list[RejectedPrediction] = []
    for item in predictions:
        change = _coerce(item)
        if isinstance(change, RejectedPrediction):
            dropped.append(change)
            continue
        step = by_step.get(change.step_id)
        if step is None:
            dropped.append(
                RejectedPrediction(
                    step_id=change.step_id,
                    target=change.target,
                    code="HZ_PREVIEW_STEP_UNKNOWN",
                    reason="the model predicted for a step this plan does not contain",
                )
            )
            continue
        if not _within_declared(step.target, change.target):
            dropped.append(
                RejectedPrediction(
                    step_id=change.step_id,
                    target=change.target,
                    code="HZ_PREVIEW_TARGET_NOT_DECLARED",
                    reason=f"{change.target} is neither the declared target {step.target} nor below it",
                )
            )
            continue
        clamped = clamp_reversibility(step.reversibility, change.reversibility)
        if clamped is not change.reversibility:
            accepted.append(
                PredictedChange(
                    step_id=change.step_id,
                    target=change.target,
                    kind=change.kind,
                    operation=change.operation,
                    reversibility=clamped,
                    mutates=change.mutates,
                    observed=change.observed,
                    precondition_digest=change.precondition_digest,
                    detail=(change.detail + f"; reversibility clamped from {change.reversibility.value}")[:_DETAIL_BOUND],
                )
            )
        else:
            accepted.append(change)
    return tuple(accepted), tuple(dropped)


def preview_plan(
    plan: Plan,
    *,
    model: object | None = None,
    authority: Authority | None = None,
    twin: ReadOnlyTwin | None = None,
) -> Preview:
    """Predict a plan's effect set.  Reads, never writes.  §5.1's "optional" path.

    ``model=None`` is a real answer, not a defect: the returned preview's availability is
    :attr:`AvailabilityState.NOT_CHECKED` and its change set is empty *and labelled*
    :data:`NOT_PREDICTED`.  Neither the plan, nor the authority, nor the filesystem is
    modified by calling this.
    """
    if not isinstance(plan, Plan):
        raise PreviewContractViolation("PREVIEW_PLAN_TYPE", type(plan).__name__)
    if model is None:
        return _absent_model_preview(plan)
    observer = twin if twin is not None else ReadOnlyTwin(authority=authority)
    model_id = str(getattr(model, "model_id", "")).strip()
    predict = getattr(model, "predict", None)
    if not model_id or not callable(predict):
        raise PreviewContractViolation(
            "PREVIEW_MODEL_SHAPE", "a preview model needs model_id and predict(step, twin)"
        )

    changes: list[PredictedChange] = []
    dropped: list[RejectedPrediction] = []
    faults: list[CapabilityFault] = []
    for step in plan.steps:
        try:
            raw = list(predict(step, observer) or ())
        except Exception as exc:  # noqa: BLE001 - a failing model is reported, never fatal
            faults.append(
                _refusal(
                    "HZ_PREVIEW_MODEL_FAILED",
                    f"{model_id} raised {type(exc).__name__} for step {step.step_id}",
                    "preview.rebind_model",
                    (step.step_id,),
                    state=AvailabilityState.UNAVAILABLE,
                )
            )
            continue
        step_changes, step_dropped = validate_predictions(plan, raw)
        changes.extend(step_changes)
        for row in step_dropped:
            dropped.append(row)
            faults.append(_refusal(row.code, row.reason, "plan.declare_target", (row.target,)))

    entries: dict[str, dict[str, object]] = {}
    for step in plan.steps:
        rows = [change.to_public_dict() for change in changes if change.step_id == step.step_id and change.target == step.target]
        if not rows:
            # No concrete prediction of *this exact* target: the §5.2 gate stays shut.
            continue
        entries[step.step_id] = {
            "digest": canonical_digest({"step_id": step.step_id, "target": step.target, "rows": rows}),
            "target": step.target,
            "changes": rows,
        }
    return Preview(
        plan_id=plan.plan_id,
        request_id=plan.request_id,
        label=PREDICTED,
        model_id=model_id,
        availability=_availability(plan, changes, dropped, faults),
        changes=tuple(changes),
        entries=entries,
        faults=tuple(faults),
        rejected_predictions=tuple(dropped),
        observations=observer.observations(),
    )


def _availability(
    plan: Plan,
    changes: Sequence[PredictedChange],
    rejected: Sequence[RejectedPrediction],
    faults: Sequence[CapabilityFault],
) -> AvailabilityState:
    if not plan.steps:
        return AvailabilityState.NOT_CHECKED
    if not changes:
        return AvailabilityState.NOT_CHECKED
    unresolved = sum(1 for change in changes if not change.observed)
    if rejected or faults or unresolved or len({c.step_id for c in changes}) < len(plan.steps):
        return AvailabilityState.DEGRADED
    return AvailabilityState.AVAILABLE
