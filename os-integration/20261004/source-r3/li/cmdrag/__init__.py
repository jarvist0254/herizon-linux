"""Command RAG engine — HZ-046 (passive manifests first, bounded help probes).

``li/qrag_client.py`` is the Command-RAG *endpoint client*; it has no manifest, inventory,
completion or probe-bounding engine, and the lane brief says to extend rather than fork it.
This package is that missing engine.  It is stdlib-only, offline, and never runs a command
by itself: :mod:`li.cmdrag.probes` takes an injected executor, and every other module is
pure text and filesystem enumeration.

Dependency direction (nothing here is imported back by ``li/hz``):

    li/cmdrag/{manifest,inventory,complete,probes,surface}.py -> li/hz/*

The three claims this package is allowed to make, and the three it is not:

* it reports coverage as ``manifested / total`` over a scanned inventory, and says out
  loud that coverage below 100% is normal (:mod:`li.cmdrag.inventory`);
* it emits exact command text only, never a rendered or normalized string
  (:mod:`li.cmdrag.complete`), and the same exact completions with AI disabled
  (ARCHITECTURE §5.1);
* it classifies a command as ``exact`` only from a passive manifest, never from presence
  in ``PATH`` (§13 #2), and an absent manifest is ``NOT_CHECKED``, which cannot be
  rendered as success (:mod:`li.cmdrag.surface`).
"""
from li.hz.availability import (
    NON_SUCCESS_STATES,
    AvailabilityState,
    CapabilityFault,
)
from li.cmdrag.complete import (
    DEFAULT_FUZZY_CUTOFF,
    Completion,
    CompletionError,
    CompletionResult,
    complete,
    fold_key,
)
from li.cmdrag.inventory import (
    COVERAGE_NOTICE,
    INVENTORY_MODEL_FIELDS,
    MAX_INVENTORY_ENTRIES,
    CommandEntry,
    CoverageReport,
    Inventory,
    ShadowedEntry,
    SkippedRoot,
    build_inventory,
    default_is_executable,
    path_dirs_from_env,
)
from li.cmdrag.manifest import (
    HELP_FLAGS,
    MANIFEST_SCHEMA_VERSION,
    VERSION_CONFLICTING,
    VERSION_NOT_OBSERVED,
    VERSION_OBSERVED,
    CommandManifest,
    HelpCapture,
    PassiveManifestError,
    build_manifest,
    digest_matches,
    manifests_by_name,
    parse_version,
)
from li.cmdrag.probes import (
    PROBE_FLAGS,
    SAFE_PROBE_ALLOWLIST,
    ProbeBatch,
    ProbeOutput,
    ProbePolicy,
    ProbePolicyError,
    ProbeRefusal,
    ProbeRequest,
    ProbeResult,
    is_absolute_exe_path,
    run_help_probes,
    truncate_to_bytes,
)
from li.cmdrag.surface import (
    SURFACE_CLASSIFICATIONS,
    SURFACE_EXACT,
    SURFACE_NEEDS_MANIFEST,
    SURFACE_STATE_TABLE,
    SURFACE_UNSUPPORTED,
    SurfaceDecision,
    SurfaceError,
    SurfaceReport,
    assert_no_success_claim,
    classify_command,
    classify_surface,
    probe_advisories,
)

__all__ = [
    # the shared lane vocabulary this engine is written against
    "AvailabilityState",
    "CapabilityFault",
    "NON_SUCCESS_STATES",
    # manifest (passive)
    "HELP_FLAGS",
    "MANIFEST_SCHEMA_VERSION",
    "VERSION_CONFLICTING",
    "VERSION_NOT_OBSERVED",
    "VERSION_OBSERVED",
    "CommandManifest",
    "HelpCapture",
    "PassiveManifestError",
    "build_manifest",
    "digest_matches",
    "manifests_by_name",
    "parse_version",
    # inventory
    "COVERAGE_NOTICE",
    "INVENTORY_MODEL_FIELDS",
    "MAX_INVENTORY_ENTRIES",
    "CommandEntry",
    "CoverageReport",
    "Inventory",
    "ShadowedEntry",
    "SkippedRoot",
    "build_inventory",
    "default_is_executable",
    "path_dirs_from_env",
    # completion
    "DEFAULT_FUZZY_CUTOFF",
    "Completion",
    "CompletionError",
    "CompletionResult",
    "complete",
    "fold_key",
    # probes
    "PROBE_FLAGS",
    "SAFE_PROBE_ALLOWLIST",
    "ProbeBatch",
    "ProbeOutput",
    "ProbePolicy",
    "ProbePolicyError",
    "ProbeRefusal",
    "ProbeRequest",
    "ProbeResult",
    "is_absolute_exe_path",
    "run_help_probes",
    "truncate_to_bytes",
    # surface
    "SURFACE_CLASSIFICATIONS",
    "SURFACE_EXACT",
    "SURFACE_NEEDS_MANIFEST",
    "SURFACE_STATE_TABLE",
    "SURFACE_UNSUPPORTED",
    "SurfaceDecision",
    "SurfaceError",
    "SurfaceReport",
    "assert_no_success_claim",
    "classify_command",
    "classify_surface",
    "probe_advisories",
]
