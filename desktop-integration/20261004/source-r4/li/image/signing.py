"""HZ-051 — signed update manifests, with the signing scheme named honestly.

What was implemented and why
----------------------------
**The scheme is ``hmac-sha256`` (keyed, symmetric).  Asymmetric signing is
``NOT_CHECKED``.**

The brief for this task is explicit that a stdlib-only rule beats a borrowed crypto
library, and Python's standard library contains no Ed25519: ``hashlib``, ``hmac``,
``secrets`` and ``ssl`` give no curve arithmetic.  To be exact about why: ``cryptography``
and ``pynacl`` **are** importable in this workstation's Python 3.10 environment — they
were measured, not assumed — but the stdlib-only rule forbids importing them, so no
asymmetric code path exists here and none is pretended.  This module ships what it can
actually verify — a keyed HMAC-SHA256 envelope over the canonical manifest digest — and
labels it exactly that, in the artifact itself (``"scheme": "hmac-sha256"``) and in
:data:`ASYMMETRIC_VERDICT`.

What that does *not* buy, stated plainly because an update system is where this
distinction bites:

* HMAC is **symmetric**.  Any node that can verify can also forge.  A fielded Herizon
  update channel therefore cannot use this scheme: a client holding the verification key
  holds the signing key, and one extracted image compromises the whole fleet.
  ``require_asymmetric=True`` in :class:`VerificationPolicy` exists so a caller can
  demand the property it actually needs, and it returns ``NOT_CHECKED`` — never a pass.
* No hardware/keystore protection of the local key, no RFC 9421 or Sigstore style
  signature mechanics, no Secure Boot key enrolment (``docs/portfolio/LINUX_SPEC.md``
  §Boot, installation and updates makes that a separate qualification work item).

The canonical digest is :func:`li.hz.values.canonical_digest`, the same one every other
HZ-lane artifact uses, so a manifest digest computed on Windows equals the one computed
on Linux.

Key material discipline
-----------------------
Keys are generated into a caller-supplied directory, and the test suite passes
``tmp_path``.  This module refuses to write key material inside the repository, inside
``state/``, ``workspaces/``, ``logs/`` or ``results/``, and never logs a secret:
:class:`SigningKey` has no ``__repr__`` path that exposes bytes, and
:meth:`SignedManifest.to_dict` carries only the key *id*.

``E:\\python_gpu\\jarvis_staging\\20260914\\release-signing-secrets`` exists on this
workstation.  Per the task brief it is read-only and **must not be opened, copied or
used**; :func:`external_release_key_material_present` records its existence with
:func:`os.path.isdir` and nothing else — the accompanying test proves no content read
happens by making every content-reading primitive raise.

Stdlib only; no network, no subprocess, no third-party crypto.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState
from li.hz.values import BusinessValueError, canonical_digest, canonical_json, parse_iso8601_utc

__all__ = [
    "ASYMMETRIC_SCHEMES",
    "ASYMMETRIC_VERDICT",
    "HMAC_SHA256",
    "KeyMaterialRefusal",
    "KeyRecord",
    "KeyRing",
    "SIGNATURE_SCHEMES",
    "SCHEME_REGISTRY",
    "SignedManifest",
    "SigningError",
    "SigningKey",
    "TrustRefusal",
    "VerificationPolicy",
    "VerificationResult",
    "asymmetric_verdict",
    "external_release_key_material_present",
    "generate_signing_key",
    "is_symmetric_scheme",
    "load_signing_key",
    "manifest_digest",
    "sign_manifest",
    "verify_manifest",
]

#: The one scheme this module can actually produce and verify.
HMAC_SHA256 = "hmac-sha256"
#: Named, registered and refused — not silently accepted, not silently omitted.
ASYMMETRIC_SCHEMES: tuple[str, ...] = ("ed25519", "rsa-pss-sha512", "ecdsa-p256-sha256")
SIGNATURE_SCHEMES: frozenset[str] = frozenset({HMAC_SHA256}) | frozenset(ASYMMETRIC_SCHEMES)

#: Why each unimplemented scheme is what it is.  ``NOT_CHECKED`` is the §13 answer for
#: "could not be attempted offline", never a synonym for "failed".
ASYMMETRIC_VERDICT: AvailabilityState = AvailabilityState.NOT_CHECKED
ASYMMETRIC_VERDICT_REASON = (
    "asymmetric signing is NOT_CHECKED: the Python standard library (hashlib, hmac, "
    "secrets, ssl) provides no curve or RSA arithmetic, and this lane may not install a "
    "crypto dependency or download one; the implemented scheme is keyed HMAC-SHA256, "
    "which is symmetric and therefore cannot be used for a fielded update channel"
)

SCHEME_REGISTRY: Mapping[str, str] = {
    HMAC_SHA256: "implemented (stdlib hmac) — symmetric: a verifier can forge",
    "ed25519": ASYMMETRIC_VERDICT_REASON,
    "rsa-pss-sha512": "NOT_CHECKED: no stdlib arithmetic available",
    "ecdsa-p256-sha256": "NOT_CHECKED: no stdlib arithmetic available",
}

KEY_FILE_MODE = 0o600
KEYRING_SCHEMA_VERSION = 1
SIGNING_SCHEMA_VERSION = 1
SIGNATURE_FIELD = "signature"
KEY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{1,63}$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

#: Paths this module will not put a private key in, whatever the caller asks for.
FORBIDDEN_KEY_ROOTS: tuple[str, ...] = ("state", "workspaces", "logs", "results")

#: The out-of-repo staging directory named by the task brief.  Existence only, ever.
EXTERNAL_RELEASE_KEY_MATERIAL = r"E:\python_gpu\jarvis_staging\20260914\release-signing-secrets"


class SigningError(ValueError):
    """A signing or verification request that cannot be honoured."""


class KeyMaterialRefusal(RuntimeError):
    """A write or load of key material that this module refuses to perform."""


class TrustRefusal(RuntimeError):
    """A verification that failed for a stated trust reason."""


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def is_symmetric_scheme(scheme: str) -> bool:
    """Whether a verifier holding this scheme's key can also sign with it."""
    return scheme == HMAC_SHA256


def asymmetric_verdict() -> dict[str, str]:
    """The ``NOT_CHECKED`` statement, as data, for any report to embed."""
    return {
        "state": ASYMMETRIC_VERDICT.value,
        "reason": ASYMMETRIC_VERDICT_REASON,
        "implemented_scheme": HMAC_SHA256,
        "unimplemented_schemes": list(ASYMMETRIC_SCHEMES),
    }


def external_release_key_material_present(path: str = EXTERNAL_RELEASE_KEY_MATERIAL) -> bool:
    """True if the operator's release-key staging directory exists.

    This function performs ``os.path.isdir`` and nothing else.  It does not list, open,
    read, copy or hash anything inside: the brief rules that material out of this lane,
    and a build record that says "keys exist here" is the only useful statement.
    """
    return os.path.isdir(path)


# --------------------------------------------------------------------------- #
# keys
# --------------------------------------------------------------------------- #


def _assert_writable_key_location(directory: Path) -> None:
    resolved = Path(directory).resolve()
    parts = {p.lower() for p in resolved.parts}
    for forbidden in FORBIDDEN_KEY_ROOTS:
        if forbidden in parts:
            raise KeyMaterialRefusal(
                f"refusing to place signing key material under a durable operator root: {resolved}"
            )
    repo_root = Path(__file__).resolve().parents[2]
    try:
        resolved.relative_to(repo_root)
    except ValueError:
        return
    raise KeyMaterialRefusal(
        f"refusing to write private key material inside the repository ({repo_root}); "
        "generate it into a disposable directory"
    )


def _assert_readable_key_location(path: Path) -> None:
    """Key *material* may only be read from a disposable root, never the operator tree."""
    resolved = Path(path).resolve()
    parts = {p.lower() for p in resolved.parts}
    for forbidden in FORBIDDEN_KEY_ROOTS:
        if forbidden in parts:
            raise KeyMaterialRefusal(f"refusing to read key material from a durable operator root: {resolved}")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


@dataclass(frozen=True)
class SigningKey:
    """A named HMAC-SHA256 secret.  The bytes never reach a string form."""

    key_id: str
    _secret: bytes = field(repr=False)
    scheme: str = HMAC_SHA256
    created_at: str = "NOT_CHECKED"

    def __post_init__(self) -> None:
        if not KEY_ID_RE.fullmatch(str(self.key_id)):
            raise SigningError(f"invalid key id {self.key_id!r}")
        if self.scheme not in SIGNATURE_SCHEMES:
            raise SigningError(f"scheme must be one of {sorted(SIGNATURE_SCHEMES)}")
        if self.scheme != HMAC_SHA256:
            raise SigningError(
                f"scheme {self.scheme!r} is {ASYMMETRIC_VERDICT.value}: this module cannot "
                "produce or verify an asymmetric signature and will not pretend to"
            )
        if not isinstance(self._secret, (bytes, bytearray)) or len(self._secret) < 32:
            raise SigningError("an HMAC-SHA256 key needs at least 32 bytes of entropy")

    def fingerprint(self) -> str:
        """A public handle for the key: derive, never reveal."""
        return canonical_digest(["herizon-signing-key-v1", self.key_id, self.scheme])[:19]

    def secret_preview_is_absent(self) -> bool:
        """Provable non-leakage: no string form of this object contains the key bytes."""
        rendered = repr(self) + str(self) + json.dumps({"id": self.key_id, "fp": self.fingerprint()})
        return self._secret.hex() not in rendered and _b64(self._secret) not in rendered

    def sign(self, message: bytes) -> str:
        if not isinstance(message, (bytes, bytearray)):
            raise SigningError("sign takes bytes")
        return _b64(hmac.new(self._secret, bytes(message), hashlib.sha256).digest())

    def verify(self, message: bytes, signature: str) -> bool:
        if not isinstance(message, (bytes, bytearray)) or not isinstance(signature, str):
            return False
        try:
            candidate = _unb64(signature)
        except (ValueError, UnicodeDecodeError):
            return False
        expected = hmac.new(self._secret, bytes(message), hashlib.sha256).digest()
        return hmac.compare_digest(candidate, expected)


def generate_signing_key(
    directory,
    key_id: str,
    *,
    now: str | None = None,
) -> tuple[SigningKey, Path]:
    """Create a fresh HMAC-SHA256 key into ``directory`` (tests pass ``tmp_path``)."""
    target_dir = Path(directory)
    _assert_writable_key_location(target_dir)
    if not KEY_ID_RE.fullmatch(str(key_id)):
        raise SigningError(f"invalid key id {key_id!r}")
    secret = secrets.token_bytes(32)
    key = SigningKey(key_id=key_id, _secret=secret, created_at=now or _now_utc())
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"{key_id}.hmac.key"
    payload = {
        "schema_version": KEYRING_SCHEMA_VERSION,
        "scheme": HMAC_SHA256,
        "key_id": key_id,
        "created_at": key.created_at,
        "fingerprint": key.fingerprint(),
        "secret_b64url": _b64(secret),
        "warning": (
            "symmetric key: any holder can both sign and verify; not usable as a "
            "fielded update trust anchor"
        ),
    }
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, sort_keys=True, indent=2)
        handle.write("\n")
    try:
        os.chmod(path, KEY_FILE_MODE)
    except OSError:
        pass  # Windows ACLs are not POSIX modes; the file still exists and the test owns the directory
    return key, path


def load_signing_key(path) -> SigningKey:
    """Read one key file back, refusing anything that is not ``hmac-sha256``."""
    key_path = Path(path)
    _assert_readable_key_location(key_path)
    if not key_path.is_file():
        raise KeyMaterialRefusal(f"no key file at {key_path}")
    payload = json.loads(key_path.read_text(encoding="utf-8"))
    scheme = str(payload.get("scheme", ""))
    if scheme != HMAC_SHA256:
        raise SigningError(
            f"key file declares scheme {scheme!r}; only {HMAC_SHA256!r} is implemented, "
            f"asymmetric schemes are {ASYMMETRIC_VERDICT.value}"
        )
    try:
        secret = _unb64(str(payload["secret_b64url"]))
    except (KeyError, ValueError) as exc:
        raise KeyMaterialRefusal("key file has no usable secret material") from exc
    return SigningKey(
        key_id=str(payload["key_id"]),
        _secret=secret,
        scheme=scheme,
        created_at=str(payload.get("created_at", "NOT_CHECKED")),
    )


@dataclass(frozen=True)
class KeyRecord:
    """A key's trust entry: validity window and revocation, separate from the secret."""

    key_id: str
    scheme: str = HMAC_SHA256
    not_before: str | None = None
    not_after: str | None = None
    revoked: bool = False
    revoked_reason: str = ""

    def __post_init__(self) -> None:
        for name in ("not_before", "not_after"):
            value = getattr(self, name)
            if value not in (None, ""):
                parse_iso8601_utc(value)
        if self.revoked and not self.revoked_reason.strip():
            raise SigningError("a revoked key must state why; silent revocation is unauditable")

    def state_at(self, now: str) -> tuple[AvailabilityState, str]:
        if self.revoked:
            return AvailabilityState.DENIED, f"key {self.key_id} is revoked: {self.revoked_reason}"
        moment = parse_iso8601_utc(now)
        if self.not_before and moment < parse_iso8601_utc(self.not_before):
            return AvailabilityState.DENIED, f"key {self.key_id} is not valid before {self.not_before}"
        if self.not_after and moment >= parse_iso8601_utc(self.not_after):
            return AvailabilityState.DENIED, f"key {self.key_id} expired at {self.not_after}"
        return AvailabilityState.AVAILABLE, "within validity"


@dataclass(frozen=True)
class KeyRing:
    """Trusted keys plus rotation and revocation state."""

    records: Mapping[str, KeyRecord] = field(default_factory=dict)

    def __post_init__(self) -> None:
        given = dict(self.records)
        for key_id, record in given.items():
            if not isinstance(record, KeyRecord):
                raise SigningError("ring entries must be KeyRecord")
            if record.key_id != key_id:
                raise SigningError(f"ring entry {key_id!r} disagrees with its record id")
        object.__setattr__(self, "records", given)

    def with_record(self, record: KeyRecord) -> "KeyRing":
        merged = dict(self.records)
        merged[record.key_id] = record
        return KeyRing(records=merged)

    def without(self, *key_ids: str) -> "KeyRing":
        merged = dict(self.records)
        for key_id in key_ids:
            merged.pop(key_id, None)
        return KeyRing(records=merged)

    def record(self, key_id: str) -> KeyRecord | None:
        return self.records.get(key_id)

    def revoked_key_ids(self) -> tuple[str, ...]:
        return tuple(sorted(k for k, r in self.records.items() if r.revoked))

    def expired_key_ids(self, now: str) -> tuple[str, ...]:
        out = []
        for key_id, record in self.records.items():
            if record.revoked:
                continue
            state, _ = record.state_at(now)
            if state is AvailabilityState.DENIED:
                out.append(key_id)
        return tuple(sorted(out))

    def to_dict(self) -> dict[str, object]:
        """Trust state only — this is what a keyring export looks like, and it has no secrets."""
        return {
            "schema_version": KEYRING_SCHEMA_VERSION,
            "keys": [
                {
                    "key_id": r.key_id,
                    "scheme": r.scheme,
                    "not_before": r.not_before,
                    "not_after": r.not_after,
                    "revoked": r.revoked,
                    "revoked_reason": r.revoked_reason,
                }
                for _, r in sorted(self.records.items())
            ],
        }


# --------------------------------------------------------------------------- #
# manifest and envelope
# --------------------------------------------------------------------------- #


def manifest_digest(manifest: Mapping[str, object]) -> str:
    """The canonical digest a signature covers.

    A signature is taken over the *protected* subset only
    (:meth:`SignedManifest.signed_bytes`), so the expiry window and the key id cannot be
    swapped underneath a valid signature.
    """
    if not isinstance(manifest, Mapping):
        raise SigningError("manifest must be a mapping")
    return canonical_digest(dict(manifest))


@dataclass(frozen=True)
class SignedManifest:
    """A payload digest plus the protection header a signature actually covers."""

    payload: Mapping[str, object]
    payload_digest: str
    scheme: str
    key_id: str
    protected: Mapping[str, object]
    signature: str
    signed_at: str
    schema_version: int = SIGNING_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not _DIGEST_RE.fullmatch(str(self.payload_digest)):
            raise SigningError("payload_digest must be sha256:<64 hex>")
        if self.scheme not in SIGNATURE_SCHEMES:
            raise SigningError("unknown signature scheme")
        if self.scheme != HMAC_SHA256:
            raise SigningError(
                f"scheme {self.scheme!r} is {ASYMMETRIC_VERDICT.value}; this module produces "
                "no such signature"
            )
        if not KEY_ID_RE.fullmatch(str(self.key_id)):
            raise SigningError("invalid key id in envelope")
        if not self.signature.strip():
            raise SigningError("an empty signature is not a signature")

    @property
    def asymmetric(self) -> bool:
        return self.scheme in ASYMMETRIC_SCHEMES

    def signed_bytes(self) -> bytes:
        """Canonical bytes of the protected header plus the payload digest."""
        body = dict(self.protected)
        body["payload_digest"] = self.payload_digest
        return canonical_json(body).encode("utf-8")

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "scheme": self.scheme,
            "key_id": self.key_id,
            "protected": dict(self.protected),
            "payload": dict(self.payload),
            "payload_digest": self.payload_digest,
            "signed_at": self.signed_at,
            SIGNATURE_FIELD: self.signature,
            "asymmetric": self.asymmetric,
            "asymmetric_status": ASYMMETRIC_VERDICT.value if self.asymmetric else "not_applicable",
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, indent=2) + "\n"

    @classmethod
    def from_dict(cls, blob: Mapping[str, object]) -> "SignedManifest":
        try:
            return cls(
                payload=dict(blob["payload"]),
                payload_digest=str(blob["payload_digest"]),
                scheme=str(blob["scheme"]),
                key_id=str(blob["key_id"]),
                protected=dict(blob["protected"]),
                signature=str(blob[SIGNATURE_FIELD]),
                signed_at=str(blob["signed_at"]),
                schema_version=int(blob.get("schema_version", SIGNING_SCHEMA_VERSION)),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise SigningError(f"malformed signed envelope: {exc}") from exc


@dataclass(frozen=True)
class VerificationPolicy:
    """What a verifier insists on.  Defaults are the honest ones, not the convenient ones."""

    now: str = field(default_factory=_now_utc)
    require_asymmetric: bool = False
    trusted_scheme: str = HMAC_SHA256
    treat_expired_as: AvailabilityState = AvailabilityState.DENIED

    def __post_init__(self) -> None:
        parse_iso8601_utc(self.now)
        if self.trusted_scheme not in SIGNATURE_SCHEMES:
            raise SigningError("trusted_scheme must be a named scheme")
        if self.trusted_scheme not in SCHEME_REGISTRY:
            raise SigningError(
                f"{self.trusted_scheme!r} is registered but not implemented; it cannot be "
                "set as a trusted scheme"
            )
        if self.trusted_scheme in ASYMMETRIC_SCHEMES:
            raise SigningError(
                f"{self.trusted_scheme!r} is {ASYMMETRIC_VERDICT.value}: no verifier exists "
                "for it in this module"
            )


@dataclass(frozen=True)
class VerificationResult:
    """The outcome, with the reason a caller can print without leaking anything."""

    state: AvailabilityState
    passed: bool
    reason: str
    code: str
    scheme: str
    key_id: str
    payload_digest: str
    asymmetric: bool = False

    def __post_init__(self) -> None:
        if self.passed and self.state in NON_SUCCESS_STATES:
            raise TrustRefusal(
                f"{self.state.value} cannot be reported as a passing verification: {self.reason}"
            )

    def to_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "passed": self.passed,
            "code": self.code,
            "reason": self.reason,
            "scheme": self.scheme,
            "key_id": self.key_id,
            "payload_digest": self.payload_digest,
            "asymmetric": self.asymmetric,
            "asymmetric_status": ASYMMETRIC_VERDICT.value if self.scheme in ASYMMETRIC_SCHEMES else "not_applicable",
        }


def sign_manifest(
    payload: Mapping[str, object],
    key: SigningKey,
    *,
    not_before: str | None = None,
    not_after: str | None = None,
    channel: str = "developer",
    signed_at: str | None = None,
    nonce: bytes | None = None,
) -> SignedManifest:
    """Sign the canonical digest of ``payload`` under ``key``.

    ``protected`` carries everything the signature binds: version, channel and the
    validity window.  ``not_before``/``not_after`` are placed *inside* the signature, so
    moving an expiry date forward invalidates it rather than extending its life.
    """
    if not isinstance(key, SigningKey):
        raise SigningError("sign_manifest takes a SigningKey")
    digest = manifest_digest(payload)
    moment = signed_at or _now_utc()
    protected: dict[str, object] = {
        "schema_version": SIGNING_SCHEMA_VERSION,
        "scheme": key.scheme,
        "channel": str(channel),
        "signed_at": moment,
        "not_before": not_before,
        "not_after": not_after,
        "key_fingerprint": key.fingerprint(),
    }
    if nonce is not None:
        protected["nonce"] = _b64(bytes(nonce))
    envelope = SignedManifest(
        payload=dict(payload),
        payload_digest=digest,
        scheme=key.scheme,
        key_id=key.key_id,
        protected=protected,
        signature="pending",
        signed_at=moment,
    )
    signature = key.sign(envelope.signed_bytes())
    return SignedManifest(
        payload=envelope.payload,
        payload_digest=envelope.payload_digest,
        scheme=envelope.scheme,
        key_id=envelope.key_id,
        protected=envelope.protected,
        signature=signature,
        signed_at=envelope.signed_at,
        schema_version=envelope.schema_version,
    )


def verify_manifest(
    envelope: SignedManifest | Mapping[str, object],
    *,
    keys: Sequence[SigningKey],
    ring: KeyRing | None = None,
    policy: VerificationPolicy | None = None,
) -> VerificationResult:
    """Verify one envelope against the supplied keys and ring.

    Refusal order is deliberate: scheme support, then key identity, then revocation and
    expiry, then the signature itself — so a revoked key never reaches a MAC comparison
    and a caller cannot infer validity by timing.
    """
    moment = (policy or VerificationPolicy()).now
    if isinstance(envelope, Mapping):
        declared_scheme = str(envelope.get("scheme", ""))

        def refusal(state: AvailabilityState, code: str, reason: str) -> VerificationResult:
            # Built straight from the offered mapping: a verifier that throws on an
            # envelope it cannot represent reports no verdict at all.
            return VerificationResult(
                state=state,
                passed=False,
                reason=reason,
                code=code,
                scheme=declared_scheme,
                key_id=str(envelope.get("key_id", "UNKNOWN")),
                payload_digest=str(envelope.get("payload_digest", "MALFORMED")),
            )

        if declared_scheme not in SIGNATURE_SCHEMES:
            return refusal(AvailabilityState.DENIED, "SCHEME_UNSUPPORTED", f"unheard-of signature scheme {declared_scheme!r}")
        if declared_scheme in ASYMMETRIC_SCHEMES:
            return refusal(ASYMMETRIC_VERDICT, "SCHEME_NOT_CHECKED", f"{declared_scheme!r}: {ASYMMETRIC_VERDICT_REASON}")
        envelope = SignedManifest.from_dict(envelope)
    assert isinstance(envelope, SignedManifest)

    def result(state: AvailabilityState, code: str, reason: str, *, key_id: str | None = None, passed: bool = False) -> VerificationResult:
        return VerificationResult(
            state=state,
            passed=passed,
            reason=reason,
            code=code,
            scheme=envelope.scheme,
            key_id=key_id or envelope.key_id,
            payload_digest=envelope.payload_digest,
            asymmetric=envelope.asymmetric,
        )

    if envelope.scheme not in SCHEME_REGISTRY:
        return result(AvailabilityState.DENIED, "SCHEME_UNSUPPORTED", f"unheard-of scheme {envelope.scheme!r}")
    if envelope.scheme in ASYMMETRIC_SCHEMES:
        return result(
            ASYMMETRIC_VERDICT,
            "SCHEME_NOT_CHECKED",
            f"{envelope.scheme!r}: {ASYMMETRIC_VERDICT_REASON}",
        )
    if policy is not None and policy.require_asymmetric:
        return result(
            ASYMMETRIC_VERDICT,
            "ASYMMETRIC_NOT_CHECKED",
            "the caller requires an asymmetric signature; the only implemented scheme is "
            f"{HMAC_SHA256!r}, which is symmetric, so the requirement is unmet rather than met",
        )

    if ring is not None:
        record = ring.record(envelope.key_id)
        if record is None:
            return result(
                AvailabilityState.DENIED,
                "KEY_UNTRUSTED",
                f"key {envelope.key_id!r} is not in the trust ring",
            )
        state, why = record.state_at(moment)
        if state is not AvailabilityState.AVAILABLE:
            code = "KEY_REVOKED" if record.revoked else "KEY_EXPIRED"
            return result(state, code, why)
        if record.scheme != envelope.scheme:
            return result(
                AvailabilityState.DENIED,
                "SCHEME_MISMATCH",
                f"ring trusts {record.scheme} for {envelope.key_id}, envelope claims {envelope.scheme}",
            )

    candidates = [k for k in keys if k.key_id == envelope.key_id]
    if not candidates:
        return result(
            AvailabilityState.DENIED,
            "KEY_ABSENT",
            f"no key material supplied for {envelope.key_id!r}",
        )
    # The envelope's own validity window sits inside the signed ``protected`` header, so
    # these bounds cannot be stretched without breaking the signature.
    window_start = envelope.protected.get("not_before")
    window_end = envelope.protected.get("not_after")
    instant = parse_iso8601_utc(moment)
    try:
        if window_start:
            if instant < parse_iso8601_utc(str(window_start)):
                return result(
                    AvailabilityState.DENIED,
                    "ENVELOPE_NOT_YET_VALID",
                    f"the manifest is not valid before {window_start}",
                )
        if window_end:
            if instant >= parse_iso8601_utc(str(window_end)):
                return result(
                    AvailabilityState.DENIED,
                    "ENVELOPE_EXPIRED",
                    f"the manifest expired at {window_end}",
                )
    except BusinessValueError as exc:
        return result(AvailabilityState.DENIED, "ENVELOPE_WINDOW_UNREADABLE", f"validity window: {exc}")
    if manifest_digest(envelope.payload) != envelope.payload_digest:
        return result(
            AvailabilityState.DENIED,
            "PAYLOAD_DIGEST_MISMATCH",
            "the payload does not hash to the digest the envelope declares",
        )
    signed = envelope.signed_bytes()
    for key in candidates:
        if key.verify(signed, envelope.signature):
            return result(
                AvailabilityState.AVAILABLE,
                "VERIFIED",
                "signature valid over the canonical manifest digest",
                passed=True,
            )
    return result(
        AvailabilityState.DENIED,
        "SIGNATURE_INVALID",
        "no supplied key produced this signature",
    )
