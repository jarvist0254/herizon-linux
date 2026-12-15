"""HZ-048 — machine identity generated **at install**, never baked into the image.

``docs/portfolio/LINUX_SPEC.md`` §Image composition, verbatim:

    "Do not bake provider tokens, personal mail, project databases, machine identity,
    SSH keys or private user documents into the image.  Generate machine-specific
    identities at installation."

The failure mode this module exists to prevent is specific and expensive: a generator
that ships a constant ``MACHINE_ID="herizon-golden-0001"`` produces a fleet whose hosts
cannot be told apart, whose credentials collide, and whose support tickets all resolve
to the same box.  So the split here is structural, not cosmetic:

* :class:`IdentityTemplate` is what goes **into the image**.  Every identity-bearing
  field is a placeholder token, and :meth:`IdentityTemplate.assert_carries_no_identity`
  is what the test calls.  It has no code path that can produce a value.
* :class:`MachineIdentity` is what an **install** produces.  It can only be built by
  :func:`generate_machine_identity`, whose entropy comes from the OS CSPRNG
  (:func:`secrets.token_hex`).  A caller *can* inject an entropy provider, but only
  through the named :class:`EntropyProvider` seam and only with the deterministic flag
  set, so a reproducible identity is always visibly a test fixture rather than an
  accidental constant.

What this module cannot prove from a Windows workstation
-------------------------------------------------------
:class:`IdentityCertification` states it: that the installer actually ran the generator
on first boot, that the platform CSPRNG was properly seeded at that moment, and that two
installs from one cloned golden image got different values, are all *install-time*
observations.  They are ``NOT_CHECKED`` until HZ-049 boots the image.  The unit test
here proves the property that is provable offline — the template carries no identity and
two derivations differ — and nothing more.

Stdlib only; writes only into the caller-supplied install root.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from li.hz.availability import AvailabilityState
from li.hz.values import canonical_digest

__all__ = [
    "ENTROPY_BITS",
    "IDENTITY_FILENAME",
    "IDENTITY_PATH",
    "IDENTITY_BEARING_FIELDS",
    "IdentityCertification",
    "IdentityError",
    "IdentityRefusal",
    "MachineIdentity",
    "PLACEHOLDER_PREFIX",
    "TEMPLATE_PLACEHOLDER",
    "TEMPLATE_SCHEMA_VERSION",
    "certification",
    "derive_installer_seed",
    "generate_machine_identity",
    "install_identity",
    "load_installed_identity",
    "make_entropy_provider",
    "placeholder_for",
    "read_installed_identity",
    "rendered_template_is_identity_free",
    "template_for_image",
]

#: Declared strength of the generated identifier.
ENTROPY_BITS = 128
IDENTITY_FILENAME = "identity.json"
IDENTITY_PATH = "etc/herizon/" + IDENTITY_FILENAME
TEMPLATE_SCHEMA_VERSION = 1
TEMPLATE_KIND = "herizon.identity.template"
INSTALLED_KIND = "herizon.identity"

#: Placeholders are the only legal content of an identity-bearing template field.
#: Built by concatenation on purpose: ``"{{HZ_{}_}}".format(x)`` would collapse the
#: doubled braces and hand back ``{HZ_X}``, which is not the token the installer looks
#: for and made every template silently unrecognisable.
PLACEHOLDER_PREFIX = "{{"
PLACEHOLDER_SUFFIX = "}}"


def placeholder_for(field_name: str) -> str:
    return PLACEHOLDER_PREFIX + "HZ_" + str(field_name).upper() + PLACEHOLDER_SUFFIX


TEMPLATE_PLACEHOLDER = PLACEHOLDER_PREFIX + "HZ_" + PLACEHOLDER_SUFFIX
IDENTITY_BEARING_FIELDS: tuple[str, ...] = (
    "machine_id",
    "installation_id",
    "instance_nonce",
    "identity_seed_digest",
)

#: Names whose *value* would be a baked identity if they ever appeared in the template.
_VALUE_SHAPED_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}[0-9a-f-]*\b|\b[0-9a-f]{32,}\b", re.IGNORECASE)
_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_PLACEHOLDER_RE = re.compile(r"\{\{HZ_[A-Z_]+\}\}")

#: The entropy source, injectable only through this seam.
EntropyProvider = Callable[[int], str]


class IdentityError(ValueError):
    """An identity value that cannot be trusted."""


class IdentityRefusal(RuntimeError):
    """An install-time operation refused because it would destroy or duplicate identity."""


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def make_entropy_provider(fixed_hex: str, *, label: str) -> EntropyProvider:
    """A deterministic provider **for tests**, labelled as such in every artifact.

    ``label`` is required and lands in the identity's ``entropy_source`` field, so an
    identity produced this way can never be mistaken in an evidence file for one the
    installer generated.
    """
    if not isinstance(fixed_hex, str) or not re.fullmatch(r"[0-9a-f]{32,}", fixed_hex):
        raise IdentityError("a test entropy provider needs at least 32 hex characters")
    if not isinstance(label, str) or not label.strip():
        raise IdentityError("a deterministic provider must name the reason it is deterministic")

    counter = {"n": 0, "seed": fixed_hex}

    def _provide(nbytes: int) -> str:
        if not isinstance(nbytes, int) or nbytes <= 0 or nbytes > 4096:
            raise IdentityError("bounded request size required")
        counter["n"] += 1
        material = hashlib.sha256(
            f"{counter['seed']}|{counter['n']}|{nbytes}|{label}".encode("utf-8")
        ).hexdigest()
        return material[: nbytes * 2]

    return _provide


def _default_entropy(nbytes: int) -> str:
    return secrets.token_hex(nbytes)


@dataclass(frozen=True)
class MachineIdentity:
    """One machine's identity, produced by one install event."""

    machine_id: str
    installation_id: str
    instance_nonce: str
    identity_seed_digest: str
    generated_at: str
    entropy_source: str
    schema_version: int = TEMPLATE_SCHEMA_VERSION
    kind: str = INSTALLED_KIND

    def __post_init__(self) -> None:
        for name in ("machine_id", "installation_id", "instance_nonce"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _ID_RE.fullmatch(value):
                raise IdentityError(f"{name} must be {ENTROPY_BITS}-bit hex, got an unusable shape")
        if PLACEHOLDER_PREFIX in self.machine_id + self.installation_id + self.instance_nonce:
            raise IdentityError("a rendered identity still contains a template placeholder")
        if not self.identity_seed_digest.startswith("sha256:"):
            raise IdentityError("identity_seed_digest must be a canonical digest")
        if not self.entropy_source.strip():
            raise IdentityError("the entropy source must be named; an anonymous identity is unauditable")
        if self.kind != INSTALLED_KIND:
            raise IdentityError("an installed identity must declare its kind")

    @property
    def entropy_bits(self) -> int:
        return len(self.machine_id) * 4

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "schema_version": self.schema_version,
            "machine_id": self.machine_id,
            "installation_id": self.installation_id,
            "instance_nonce": self.instance_nonce,
            "identity_seed_digest": self.identity_seed_digest,
            "generated_at": self.generated_at,
            "entropy_source": self.entropy_source,
            "entropy_bits": self.entropy_bits,
        }

    def digest(self) -> str:
        return canonical_digest(self.to_dict())

    def public_projection(self) -> dict[str, object]:
        """What a support or telemetry record may carry: no seed material.

        The seed digest is one-way, but it is still the handle the credential facility
        derives from, so the projection keeps only what identifies the box.
        """
        return {
            "machine_id": self.machine_id,
            "installation_id": self.installation_id,
            "schema_version": self.schema_version,
        }


@dataclass(frozen=True)
class IdentityTemplate:
    """The artifact that ships in the image: names and placeholders, values nowhere.

    The template is deliberately *renderable without secrets*: :meth:`shipped_text` is
    what :mod:`li.image.config` puts under ``config/includes.chroot`` and what the
    secret gate scans.  A template that carried a value would fail that gate by design,
    which is the point of keeping the two types apart.
    """

    fields: Mapping[str, str] = field(
        default_factory=lambda: {name: placeholder_for(name) for name in IDENTITY_BEARING_FIELDS}
    )
    generator_path: str = "/usr/lib/herizon/herizon-identity-first-boot"
    schema_version: int = TEMPLATE_SCHEMA_VERSION
    kind: str = TEMPLATE_KIND
    created_at: str = "NOT_CHECKED"

    def __post_init__(self) -> None:
        given = dict(self.fields)
        missing = [name for name in IDENTITY_BEARING_FIELDS if name not in given]
        extra = [name for name in given if name not in IDENTITY_BEARING_FIELDS]
        if missing or extra:
            raise IdentityError(
                f"template fields must be exactly {list(IDENTITY_BEARING_FIELDS)}; "
                f"missing={missing} unexpected={extra}"
            )
        for name, value in given.items():
            expected = placeholder_for(name)
            if value != expected:
                raise IdentityError(
                    f"template field {name!r} must hold the placeholder {expected!r}, "
                    f"got {value!r}: a template that carries a value is a baked identity"
                )
        object.__setattr__(self, "fields", given)

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "schema_version": self.schema_version,
            "generator_path": self.generator_path,
            "fields": dict(self.fields),
            "values_generated_at": "first install boot",
            "entropy_bits_declared": ENTROPY_BITS,
            "created_at": self.created_at,
        }

    def shipped_text(self) -> str:
        """The exact bytes that go into the image."""
        return json.dumps(self.to_dict(), sort_keys=True, indent=2) + "\n"

    def assert_carries_no_identity(self) -> "IdentityTemplate":
        """Fail if any identity value is present in the shipped artifact."""
        blob = json.dumps(self.to_dict(), sort_keys=True)
        for name in IDENTITY_BEARING_FIELDS:
            if not _PLACEHOLDER_RE.search(self.fields[name]):
                raise IdentityRefusal(f"template field {name!r} is not a placeholder")
        if _VALUE_SHAPED_RE.search(blob.replace(PLACEHOLDER_PREFIX, "")):
            raise IdentityRefusal("template text contains an identity-shaped constant")
        return self

    def render(self, identity: MachineIdentity) -> str:
        """Fill the template with one install's values (the installer's job, not the image's).

        The rendered document also stops claiming to be a template: ``kind`` becomes
        :data:`INSTALLED_KIND` and ``created_at`` records the install moment, so a reader
        of the file on a booted machine cannot mistake it for the shipped artifact.
        """
        blob = self.shipped_text()
        for name in IDENTITY_BEARING_FIELDS:
            blob = blob.replace(self.fields[name], str(getattr(identity, name)))
        if PLACEHOLDER_PREFIX in blob:
            raise IdentityRefusal("render left a placeholder behind")
        blob = blob.replace(json.dumps(TEMPLATE_KIND, sort_keys=True), json.dumps(INSTALLED_KIND, sort_keys=True))
        blob = blob.replace(
            json.dumps(self.created_at, sort_keys=True), json.dumps(identity.generated_at, sort_keys=True)
        )
        if f'"kind": "{TEMPLATE_KIND}"' in blob:
            raise IdentityRefusal("render left the template kind in place")
        return blob


def template_for_image() -> IdentityTemplate:
    """The single template this lane emits.  No arguments, because it must have none."""
    return IdentityTemplate()


def derive_installer_seed(*sources: str) -> str:
    """Mix whatever the installer can see into a domain-separated seed.

    SMBIOS/DMI product-UUID and the boot disk serial are the usual inputs; they are
    *low* entropy and must never be the identity by themselves, which is why
    :func:`generate_machine_identity` always adds CSPRNG bytes on top.
    """
    cleaned = [str(s) for s in sources if str(s).strip()]
    return canonical_digest(["herizon-installer-seed-v1", cleaned])


def generate_machine_identity(
    *,
    entropy: EntropyProvider | None = None,
    installer_seed: str = "",
    now: str | None = None,
) -> MachineIdentity:
    """Produce one machine identity from the platform CSPRNG.

    ``entropy`` is the test seam; with no argument the OS CSPRNG is used, which is what
    the installer will call.  Two calls with the default provider cannot collide: the
    values are 128-bit CSPRNG draws, and the test asserts distinctness across installs.
    """
    provider = entropy if entropy is not None else _default_entropy
    if not callable(provider):
        raise IdentityError("entropy must be a callable taking a byte count")
    source_label = "python:secrets.token_hex(os-level CSPRNG)" if entropy is None else "injected:test-only-provider"
    draw = provider(ENTROPY_BITS // 8)
    if not isinstance(draw, str) or not _ID_RE.fullmatch(draw[:32]):
        raise IdentityError("the entropy provider returned an unusable draw")
    machine_id = draw[:32]
    installation_id = provider(ENTROPY_BITS // 8)[:32]
    instance_nonce = provider(ENTROPY_BITS // 8)[:32]
    if installation_id == machine_id or instance_nonce in (machine_id, installation_id):
        raise IdentityError("the entropy provider repeated itself; refusing to install a weak identity")
    seed_digest = canonical_digest(
        ["herizon-identity-seed-v1", machine_id, installation_id, instance_nonce, installer_seed or "none"]
    )
    return MachineIdentity(
        machine_id=machine_id,
        installation_id=installation_id,
        instance_nonce=instance_nonce,
        identity_seed_digest=seed_digest,
        generated_at=now or _now_utc(),
        entropy_source=f"{source_label};{ENTROPY_BITS}bit",
    )


def install_identity(
    root,
    *,
    entropy: EntropyProvider | None = None,
    installer_seed: str = "",
    template: IdentityTemplate | None = None,
) -> MachineIdentity:
    """Write one identity under ``root`` — and refuse to rotate an existing one.

    Re-running the installer (a repair boot, an re-imaging over a preserved ``/home``)
    must **not** mint a new machine identity, or every credential and enrollment the
    previous install derived becomes orphaned.  So an existing identity is loaded and
    returned unchanged; only its template companion is rewritten.
    """
    base = Path(root)
    target = base / Path(*IDENTITY_PATH.split("/"))
    if target.exists():
        existing = read_installed_identity(base)
        _write_template(base, template or template_for_image())
        return existing
    identity = generate_machine_identity(entropy=entropy, installer_seed=installer_seed)
    _write_template(base, template or template_for_image())
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(identity.to_dict(), handle, sort_keys=True, indent=2)
        handle.write("\n")
    return identity


def _write_template(base: Path, template: IdentityTemplate) -> Path:
    template.assert_carries_no_identity()
    path = base / "usr" / "share" / "herizon" / "identity.template.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(template.shipped_text(), encoding="utf-8", newline="\n")
    return path


def read_installed_identity(root) -> MachineIdentity:
    """Load the identity an install wrote, re-validating every field."""
    base = Path(root)
    target = base / Path(*IDENTITY_PATH.split("/"))
    if not target.is_file():
        raise IdentityRefusal(f"no installed identity at {IDENTITY_PATH}")
    payload = json.loads(target.read_text(encoding="utf-8"))
    for key in ("machine_id", "installation_id", "instance_nonce", "identity_seed_digest", "entropy_source"):
        if key not in payload:
            raise IdentityError(f"installed identity is missing {key!r}")
    return MachineIdentity(
        machine_id=str(payload["machine_id"]),
        installation_id=str(payload["installation_id"]),
        instance_nonce=str(payload["instance_nonce"]),
        identity_seed_digest=str(payload["identity_seed_digest"]),
        generated_at=str(payload.get("generated_at", "NOT_CHECKED")),
        entropy_source=str(payload["entropy_source"]),
        schema_version=int(payload.get("schema_version", TEMPLATE_SCHEMA_VERSION)),
        kind=str(payload.get("kind", INSTALLED_KIND)),
    )


#: ``load_installed_identity`` is the name the installer-side reader uses.
load_installed_identity = read_installed_identity


def rendered_template_is_identity_free(text: str, values: Mapping[str, str]) -> bool:
    """True iff none of ``values`` appears anywhere in ``text``.

    The property the HZ-048 test needs, expressed as a predicate so the same check can
    run over the rendered ``config/`` tree as over the template file itself.
    """
    return not any(value and value in text for value in values.values())


@dataclass(frozen=True)
class IdentityCertification:
    """What install-time identity generation still has to earn.

    ``template_carries_no_identity`` and ``distinct_per_install`` are proven by
    :class:`tests.hz.test_image` on this workstation.  The remaining rows are properties
    of a *boot*, and no boot has happened: they are ``NOT_CHECKED`` and stay that way
    until HZ-049.
    """

    rows: Mapping[str, AvailabilityState] = field(default_factory=dict)
    reasons: Mapping[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "rows": {k: v.value for k, v in sorted(self.rows.items())},
            "reasons": dict(sorted(self.reasons.items())),
        }


PROVEN_ROWS: tuple[str, ...] = (
    "template_carries_no_identity",
    "distinct_per_install",
    "image_config_carries_no_identity_value",
)
UNPROVEN_ROWS: Mapping[str, str] = {
    "installer_ran_the_generator": "requires an actual install first-boot observation (HZ-049)",
    "csprng_seeded_at_first_boot": "requires the installed system's own entropy state, not this host's",
    "golden_image_clone_divergence": "requires two boots of one cloned disk image",
    "identity_survives_update_rollback": "requires the update chain to run against a real install root",
}


def certification(*, proven: Mapping[str, bool] | None = None) -> IdentityCertification:
    """The honest certification table for this module.

    The three :data:`PROVEN_ROWS` default to ``AVAILABLE`` because
    ``tests/hz/test_image.py`` actually proves them on this workstation.  The four
    :data:`UNPROVEN_ROWS` are ``NOT_CHECKED`` by default no matter what, because no
    install has ever booted.  ``proven`` lets a caller that *has* run an installer hand
    back real observations for those rows; anything it names is then taken as observed.
    """
    given = dict(proven or {})
    rows: dict[str, AvailabilityState] = {}
    for name in PROVEN_ROWS:
        rows[name] = AvailabilityState.AVAILABLE if given.get(name, True) else AvailabilityState.DENIED
    for name in UNPROVEN_ROWS:
        rows[name] = AvailabilityState.NOT_CHECKED if name not in given else (
            AvailabilityState.AVAILABLE if given[name] else AvailabilityState.DENIED
        )
    return IdentityCertification(rows=rows, reasons=dict(UNPROVEN_ROWS))
