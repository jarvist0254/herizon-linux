"""Herizon OS image lane — HZ-048 (reproducible image) and HZ-051 (signed chain).

Ownership: ``docs/verification/2026-09-24-hz004-source-map-and-file-ownership.md``
section B, row ``image``.  This package's slice of that row is the *declared-input*
side of the developer image: the configuration, its inventory, its gates, and its
update/rollback ledger.  ``li/image/vm/**`` and the boot attempts belong to a different
writer and are not imported here.

Requirement → module:

* HZ-048 "reproducible image build from declared inputs" → :mod:`li.image.config`
  (declared live-build inputs plus :func:`~li.image.config.ImageConfig.fingerprint`, and
  :data:`~li.image.config.NON_CERTIFIED_BY_FINGERPRINT` saying what a fingerprint cannot
  settle).
* HZ-048 "SBOM / license inventory" → :mod:`li.image.sbom`.
* HZ-048 "no secrets in image" → :mod:`li.image.secretscan`.
* HZ-048 "machine identity generated at install" → :mod:`li.image.identity`.
* HZ-051 "signed update + rollback chain" → :mod:`li.image.signing` (envelopes) and
  :mod:`li.image.chain` (lineage, expiry, revocation, migration compatibility, rollback).

Dependency direction (nothing in ``li/hz`` or elsewhere imports this package):

    li/image/{config,sbom,identity,signing,chain}.py -> li/image/secretscan.py -> li/hz/*

The lane-wide honesty rule, restated here because both requirements are exactly about it:
**a claim that needs a real build, a real boot, or an asymmetric signature is
``NOT_CHECKED``, never ``PASS``.**  ``AvailabilityState.NOT_CHECKED`` is in
:data:`li.hz.availability.NON_SUCCESS_STATES`, so no verdict object in this package can be
constructed that reports a non-success state as a pass — that is enforced in
``__post_init__``, not in prose.

Stdlib only; every entry point is offline; nothing here runs ``lb``, ``docker``, a VM, a
package manager, or a network call.
"""
from li.image.chain import (
    ARTIFACT_AXIS,
    GENESIS_DIGEST,
    ChainEntry,
    ChainObservation,
    ChainRefusal,
    ChainViolation,
    MigrationStep,
    UpdateChain,
    UpdateManifest,
    UserDataState,
    digest_tree,
    genesis,
    migration_route,
)
from li.image.config import (
    BUILD_SYSTEM,
    BUILD_TOOL,
    BUILD_TOOL_VERSION,
    NON_CERTIFIED_BY_FINGERPRINT,
    VERSION_NOT_CHECKED,
    ArchiveSpec,
    BinarySpec,
    BootOptions,
    BootstrapSpec,
    ConfigError,
    ConfigOverlay,
    HerizonComponent,
    ImageAcceptance,
    ImageConfig,
    InputDrift,
    KernelSpec,
    PackageList,
    PackagePin,
    acceptance_verdict,
    compare_input_fingerprints,
    declared_criteria,
    herizon_developer_candidate,
)
from li.image.identity import (
    ENTROPY_BITS,
    IDENTITY_BEARING_FIELDS,
    IDENTITY_PATH,
    IdentityCertification,
    IdentityError,
    IdentityRefusal,
    IdentityTemplate,
    MachineIdentity,
    certification,
    derive_installer_seed,
    generate_machine_identity,
    install_identity,
    read_installed_identity,
    template_for_image,
)
from li.image.sbom import (
    DECLARED,
    EVIDENCE_CLASSES,
    LICENSE_NOT_CHECKED,
    NOT_CHECKED,
    OBSERVED,
    SPEC_VERSION,
    Component,
    InventoryDiff,
    SbomDocument,
    SbomError,
    SbomVerdict,
    component_for_pin,
    cross_check,
    declared_components,
    dpkg_status_components,
    gate as sbom_gate,
    observed_components_from_tree,
    observed_license_from_copyright,
    sbom_for_config,
    unknown_components,
)
from li.image.secretscan import (
    DEFAULT_EXCLUDE_DIRS,
    KNOWN_SECRET_NAMES,
    KNOWN_TOKEN_PREFIXES,
    Finding,
    RedactionRefusal,
    ScanCoverageRefusal,
    SecretScanError,
    SecretScanReport,
    SecretScanVerdict,
    Severity,
    SkippedFile,
    SuppressedHit,
    TOKEN_REDACTION,
    digest_suppression_reason,
    findings_by_rule,
    gate as secretscan_gate,
    looks_like_secret_material,
    scan_text,
    scan_tree,
    shannon_entropy_bits_per_char,
)
from li.image.signing import (
    ASYMMETRIC_SCHEMES,
    ASYMMETRIC_VERDICT,
    ASYMMETRIC_VERDICT_REASON,
    HMAC_SHA256,
    SCHEME_REGISTRY,
    KeyMaterialRefusal,
    KeyRecord,
    KeyRing,
    SignedManifest,
    SigningError,
    SigningKey,
    TrustRefusal,
    VerificationPolicy,
    VerificationResult,
    asymmetric_verdict,
    external_release_key_material_present,
    generate_signing_key,
    is_symmetric_scheme,
    load_signing_key,
    manifest_digest,
    sign_manifest,
    verify_manifest,
)

__all__ = [
    # --- HZ-048: declared inputs and reproducibility ------------------------
    "BUILD_SYSTEM",
    "BUILD_TOOL",
    "BUILD_TOOL_VERSION",
    "VERSION_NOT_CHECKED",
    "NON_CERTIFIED_BY_FINGERPRINT",
    "ArchiveSpec",
    "BootstrapSpec",
    "BinarySpec",
    "BootOptions",
    "KernelSpec",
    "HerizonComponent",
    "PackageList",
    "PackagePin",
    "ConfigOverlay",
    "ConfigError",
    "ImageConfig",
    "ImageAcceptance",
    "InputDrift",
    "acceptance_verdict",
    "declared_criteria",
    "compare_input_fingerprints",
    "herizon_developer_candidate",
    # --- HZ-048: SBOM and license inventory ---------------------------------
    "SPEC_VERSION",
    "DECLARED",
    "OBSERVED",
    "NOT_CHECKED",
    "EVIDENCE_CLASSES",
    "LICENSE_NOT_CHECKED",
    "Component",
    "SbomDocument",
    "SbomError",
    "SbomVerdict",
    "InventoryDiff",
    "component_for_pin",
    "declared_components",
    "dpkg_status_components",
    "observed_components_from_tree",
    "observed_license_from_copyright",
    "sbom_for_config",
    "unknown_components",
    "cross_check",
    "sbom_gate",
    # --- HZ-048: no secrets in the image ------------------------------------
    "TOKEN_REDACTION",
    "KNOWN_SECRET_NAMES",
    "KNOWN_TOKEN_PREFIXES",
    "DEFAULT_EXCLUDE_DIRS",
    "Severity",
    "Finding",
    "SuppressedHit",
    "SkippedFile",
    "SecretScanReport",
    "SecretScanVerdict",
    "SecretScanError",
    "ScanCoverageRefusal",
    "RedactionRefusal",
    "scan_tree",
    "scan_text",
    "findings_by_rule",
    "digest_suppression_reason",
    "looks_like_secret_material",
    "shannon_entropy_bits_per_char",
    "secretscan_gate",
    # --- HZ-048: machine identity at install ---------------------------------
    "ENTROPY_BITS",
    "IDENTITY_PATH",
    "IDENTITY_BEARING_FIELDS",
    "IdentityTemplate",
    "MachineIdentity",
    "IdentityCertification",
    "IdentityError",
    "IdentityRefusal",
    "template_for_image",
    "generate_machine_identity",
    "derive_installer_seed",
    "install_identity",
    "read_installed_identity",
    "certification",
    # --- HZ-051: signing ------------------------------------------------------
    "HMAC_SHA256",
    "ASYMMETRIC_SCHEMES",
    "ASYMMETRIC_VERDICT",
    "ASYMMETRIC_VERDICT_REASON",
    "SCHEME_REGISTRY",
    "SigningError",
    "SigningKey",
    "KeyMaterialRefusal",
    "KeyRecord",
    "KeyRing",
    "SignedManifest",
    "VerificationPolicy",
    "VerificationResult",
    "TrustRefusal",
    "manifest_digest",
    "sign_manifest",
    "verify_manifest",
    "generate_signing_key",
    "load_signing_key",
    "is_symmetric_scheme",
    "asymmetric_verdict",
    "external_release_key_material_present",
    # --- HZ-051: update and rollback chain -----------------------------------
    "GENESIS_DIGEST",
    "ARTIFACT_AXIS",
    "MigrationStep",
    "UpdateManifest",
    "UserDataState",
    "ChainEntry",
    "ChainObservation",
    "ChainRefusal",
    "ChainViolation",
    "UpdateChain",
    "digest_tree",
    "genesis",
    "migration_route",
]
