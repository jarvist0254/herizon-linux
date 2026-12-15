"""HZ-048 — declared-input live-build configuration for a Herizon OS image.

The claim this module is allowed to make is narrow and is the only one that can be
made from a Windows workstation with no ``lb`` on it: *the inputs a build consumes are
declared, enumerable and fingerprintable*.  ``ImageConfig.fingerprint()`` is a digest
over that declared input set, so a rebuild that consumed different inputs is
detectable.  That is a necessary condition for reproducibility, not reproducibility.

The real blocker, stated where a reader cannot miss it
-----------------------------------------------------
Nothing here can, or does, certify that a *Herizon image* is reproducible.  Four
things require an actual ``lb build`` run (and, for boot, an actual VM — HZ-049):

1. the resolved package set, i.e. what ``debootstrap``/``apt`` actually pulled in for
   the declared areas/components/pins (a declared pin list is not a lockfile until
   ``apt`` has resolved it);
2. the built artifact digest (``.image.isohybrid``, ``.sha256``, per-partition
   contents), and whether two runs from the same declared inputs produce the same
   bytes;
3. the ``lb`` toolchain identity itself (live-build version, its deb822 control data,
   the host ``debootstrap``/``squashfs-tools``/``syslinux``/``grub`` versions), which is
   an *input* to reproducibility and is deliberately ``NOT_CHECKED`` here;
4. that the emitted key/value names are the ones the installed ``lb`` version reads.
   The layout follows ``live-build(7)``'s ``config/{bootstrap,archive,architectures,
   binary,boot,hooks,includes.*,package-lists}`` tree; exact per-version key names are
   unverifiable offline.

:func:`acceptance_verdict` returns the per-criterion states and never returns
``AVAILABLE`` for criteria 1-4.  See ``NON_CERTIFIED_BY_FINGERPRINT``.

Dependency direction (nothing in ``li/hz`` or ``li/image`` imports this back except
:mod:`li.image.sbom`, which consumes the declared package set):

    li/image/{config,sbom,identity}.py -> li/image/secretscan.py -> li/hz/values.py

Stdlib only; no network, no subprocess, no docker, no VM, no writes outside the
caller-supplied root.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from li.hz.availability import AvailabilityState
from li.hz.values import canonical_digest

__all__ = [
    "ARCHIVE_AREAS_DEFAULT",
    "BINARY_STAGE",
    "BOOT_BINARY",
    "BOOT_UEFI",
    "BOOTSTRAP_STAGE",
    "BOOTLOADERS",
    "BUILD_SYSTEM",
    "BUILD_TOOL",
    "BUILD_TOOL_VERSION",
    "CHROOT_STAGE",
    "ConfigError",
    "ConfigOverlay",
    "DeclaredCriterion",
    "IMAGE_CONFIG_SCHEMA_VERSION",
    "INSTALLER_STAGE",
    "ArchiveSpec",
    "BinarySpec",
    "BootOptions",
    "BootstrapSpec",
    "HerizonComponent",
    "ImageAcceptance",
    "ImageConfig",
    "InputDrift",
    "KernelSpec",
    "PACKAGE_LIST_PATH",
    "PackageList",
    "PackagePin",
    "STAGES",
    "VERSION_NOT_CHECKED",
    "NON_CERTIFIED_BY_FINGERPRINT",
    "acceptance_verdict",
    "compare_input_fingerprints",
    "declared_criteria",
    "herizon_developer_candidate",
]

#: The build system this configuration is a candidate input for.  Declaring it is not
#: running it.
BUILD_SYSTEM = "live-build"
BUILD_TOOL = "lb"
#: Deliberately ``NOT_CHECKED``: the toolchain version is itself a reproducibility input
#: and cannot be observed without executing ``lb version`` on the build host.
BUILD_TOOL_VERSION = "NOT_CHECKED"

IMAGE_CONFIG_SCHEMA_VERSION = 1

BINARY_STAGE = "binary"
CHROOT_STAGE = "chroot"
INSTALLER_STAGE = "installer"
BOOTSTRAP_STAGE = "bootstrap"
STAGES: frozenset[str] = frozenset(
    {BINARY_STAGE, CHROOT_STAGE, INSTALLER_STAGE, BOOTSTRAP_STAGE}
)

BOOT_BINARY = "grub-pc"
BOOT_UEFI = "grub-efi-amd64"
BOOTLOADERS: frozenset[str] = frozenset({BOOT_BINARY, BOOT_UEFI, "syslinux", "extlinux", "none"})

#: live-build reads package lists from ``config/package-lists/<name>.list.<stage>``.
PACKAGE_LIST_PATH = "config/package-lists/{name}.list.{stage}"

ARCHIVE_AREAS_DEFAULT: tuple[str, ...] = ("main", "contrib", "non-free", "non-free-firmware")

#: A pin whose version was not pinned by the operator.  Never filled in by inference.
VERSION_NOT_CHECKED = "NOT_CHECKED"

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+._-]{0,62}$")
_LIST_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+._-]{0,40}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+~:._-]{0,127}$")
_ARCH_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
_REL_PATH_RE = re.compile(r"^config/[A-Za-z0-9._/-]{1,200}$")
_MIRROR_RE = re.compile(r"^https?://[^/\s]+/[^\s]*$")


class ConfigError(ValueError):
    """A declared input that cannot be represented, hashed or defended."""


# --------------------------------------------------------------------------- #
# overlays: files the operator drops into the config tree
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ConfigOverlay:
    """A declared file inside ``config/`` whose *content* is part of the inputs.

    The content is carried as text here only because the config tree is text.  A
    :class:`ConfigOverlay` refuses to be created when :mod:`li.image.secretscan` would
    flag its content, and refuses the live-build credential-bearing filenames outright
    (``config/archives/*.authentication``, ``*.key``, ``*.gpg``): those are real
    live-build inputs, they hold secrets by design, and the correct Herizon answer is
    to source them at build time from the operator's secret facility, never to declare
    them into a fingerprintable, committable config tree.
    """

    relative_path: str
    content: str
    mode: str = "0644"

    def __post_init__(self) -> None:
        path = str(self.relative_path).replace("\\", "/")
        if not _REL_PATH_RE.match(path):
            raise ConfigError(f"overlay path must be a config/ relative path: {self.relative_path!r}")
        if ".." in path.split("/") or path.startswith("/"):
            raise ConfigError(f"overlay path escapes the config tree: {path!r}")
        object.__setattr__(self, "relative_path", path)
        if not isinstance(self.content, str):
            raise ConfigError("overlay content must be text; binary inputs are declared by digest")
        base = path.rsplit("/", 1)[-1].lower()
        for suffix in (".authentication", ".auth", ".key", ".gpg", ".p12", ".pem"):
            if base.endswith(suffix):
                raise ConfigError(
                    f"credential-bearing live-build input {path!r} must not be declared "
                    "into the config tree; source it at build time"
                )
        # Late import keeps secretscan the leaf of the dependency graph.
        from li.image.secretscan import looks_like_secret_material

        hit = looks_like_secret_material(self.content)
        if hit:
            raise ConfigError(
                f"overlay {path!r} would be flagged by the image secret gate "
                f"(rule {hit.rule_id}); refusing to declare secret material into the build"
            )
        if self.mode not in ("0644", "0755", "0600"):
            raise ConfigError("unsupported overlay mode")

    @property
    def digest(self) -> str:
        return canonical_digest(self.content)

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.relative_path,
            "digest": self.digest,
            "size": len(self.content.encode("utf-8")),
            "mode": self.mode,
        }


# --------------------------------------------------------------------------- #
# packages
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class PackagePin:
    """One declared package.  An unpinned version stays visibly unpinned."""

    name: str
    version: str = VERSION_NOT_CHECKED
    architecture: str = ""
    operator_locked: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _NAME_RE.match(self.name):
            raise ConfigError(f"invalid Debian package name: {self.name!r}")
        version = self.version
        if version is None or (isinstance(version, str) and not version.strip()):
            object.__setattr__(self, "version", VERSION_NOT_CHECKED)
            return
        if not isinstance(version, str):
            raise ConfigError("package version must be text")
        if version != VERSION_NOT_CHECKED and not _VERSION_RE.match(version):
            raise ConfigError(f"invalid package version: {version!r}")
        if self.architecture and not _ARCH_RE.match(self.architecture):
            raise ConfigError(f"invalid architecture: {self.architecture!r}")

    @property
    def version_is_declared(self) -> bool:
        return self.version != VERSION_NOT_CHECKED

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {"name": self.name, "version": self.version}
        if self.architecture:
            out["architecture"] = self.architecture
        if self.operator_locked:
            out["locked"] = True
        return out


@dataclass(frozen=True)
class PackageList:
    """``config/package-lists/<name>.list.<stage>``."""

    name: str
    stage: str
    packages: tuple[PackagePin, ...]

    def __post_init__(self) -> None:
        if not _LIST_NAME_RE.match(str(self.name)):
            raise ConfigError(f"invalid package-list name: {self.name!r}")
        if self.stage not in STAGES:
            raise ConfigError(f"stage must be one of {sorted(STAGES)}")
        pins = tuple(self.packages)
        seen: set[str] = set()
        for pin in pins:
            if not isinstance(pin, PackagePin):
                raise ConfigError("package lists hold PackagePin only")
            if pin.name in seen:
                raise ConfigError(f"duplicate package {pin.name!r} in {self.name}.list.{self.stage}")
            seen.add(pin.name)
        object.__setattr__(self, "packages", pins)

    @property
    def path(self) -> str:
        return PACKAGE_LIST_PATH.format(name=self.name, stage=self.stage)

    def unpinned(self) -> tuple[PackagePin, ...]:
        return tuple(p for p in self.packages if not p.version_is_declared)

    def to_text(self) -> str:
        lines = [f"# declared by li.image.config for {BUILD_TOOL} ({self.stage})"]
        for pin in self.packages:
            suffix = "" if pin.version_is_declared else "  # version NOT_CHECKED"
            lines.append(f"{pin.name} {pin.version}{suffix}")
        return "\n".join(lines) + "\n"

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "stage": self.stage,
            "path": self.path,
            "packages": [p.to_dict() for p in self.packages],
        }


# --------------------------------------------------------------------------- #
# config sections
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ArchiveSpec:
    """``config/archive/archive.conf`` inputs: areas, components, mirrors."""

    distribution: str
    parent_distribution: str = ""
    areas: tuple[str, ...] = ARCHIVE_AREAS_DEFAULT
    components: tuple[str, ...] = ()
    mirror_binary: str = ""
    mirror_security: str = ""
    mirror_updates: str = ""
    backports: bool = False
    archivedir: str = "pool"

    def __post_init__(self) -> None:
        if not isinstance(self.distribution, str) or not re.fullmatch(r"[a-z0-9+.-]{1,32}", self.distribution):
            raise ConfigError(f"invalid distribution: {self.distribution!r}")
        areas = tuple(str(a).strip() for a in self.areas)
        if not areas or any(not a for a in areas):
            raise ConfigError("at least one archive area is required")
        if len(set(areas)) != len(areas):
            raise ConfigError("duplicate archive area")
        object.__setattr__(self, "areas", areas)
        comps = tuple(str(c).strip() for c in self.components)
        if any(not c for c in comps) or len(set(comps)) != len(comps):
            raise ConfigError("components must be non-empty and unique")
        object.__setattr__(self, "components", comps)
        for label, value in (
            ("mirror_binary", self.mirror_binary),
            ("mirror_security", self.mirror_security),
            ("mirror_updates", self.mirror_updates),
        ):
            if not value:
                continue
            if not _MIRROR_RE.match(value):
                raise ConfigError(f"{label} must be an http(s) URL: {value!r}")
            netloc = value.split("://", 1)[1].split("/", 1)[0]
            if "@" in netloc:
                raise ConfigError(
                    f"{label} carries embedded credentials; live-build archive "
                    "authentication is a build-time secret, not a declared input"
                )
        if self.parent_distribution and not re.fullmatch(r"[a-z0-9+.-]{1,32}", self.parent_distribution):
            raise ConfigError(f"invalid parent distribution: {self.parent_distribution!r}")

    def to_dict(self) -> dict[str, object]:
        return {
            "distribution": self.distribution,
            "parent_distribution": self.parent_distribution,
            "areas": list(self.areas),
            "components": list(self.components),
            "mirror_binary": self.mirror_binary,
            "mirror_security": self.mirror_security,
            "mirror_updates": self.mirror_updates,
            "backports": self.backports,
            "archivedir": self.archivedir,
        }


@dataclass(frozen=True)
class BootstrapSpec:
    """``config/bootstrap/bootstrap.conf`` inputs."""

    architecture: str
    bootstrap: str = "debootstrap"
    parent_architecture: str = ""
    mirror: str = ""
    distribution: str = ""
    variants: tuple[str, ...] = ()
    include: tuple[str, ...] = ()
    keyring_packages: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _ARCH_RE.match(str(self.architecture)):
            raise ConfigError(f"invalid architecture: {self.architecture!r}")
        if self.bootstrap not in ("debootstrap", "mmdebstrap", "mirage-bootstrap-debian"):
            raise ConfigError(f"unsupported bootstrap program: {self.bootstrap!r}")
        if self.mirror and not _MIRROR_RE.match(self.mirror):
            raise ConfigError("bootstrap mirror must be an http(s) URL")
        if self.mirror and "@" in self.mirror.split("://", 1)[1].split("/", 1)[0]:
            raise ConfigError("bootstrap mirror must not carry credentials")
        object.__setattr__(self, "variants", tuple(str(v) for v in self.variants))
        inc = tuple(str(v) for v in self.include)
        for name in inc + tuple(self.keyring_packages):
            if not _NAME_RE.match(name):
                raise ConfigError(f"invalid bootstrap include package: {name!r}")
        object.__setattr__(self, "include", inc)
        object.__setattr__(self, "keyring_packages", tuple(str(v) for v in self.keyring_packages))

    def to_dict(self) -> dict[str, object]:
        return {
            "architecture": self.architecture,
            "parent_architecture": self.parent_architecture,
            "bootstrap": self.bootstrap,
            "mirror": self.mirror,
            "distribution": self.distribution,
            "variants": list(self.variants),
            "include": list(self.include),
            "keyring_packages": list(self.keyring_packages),
        }


@dataclass(frozen=True)
class BinarySpec:
    """``config/binary.conf`` inputs (the target filesystem, not the ISO bytes)."""

    architecture: str
    filesystem: str = "squashfs"
    blocksize: int = 0
    bootable: bool = True
    hybrid: bool = True
    persistent: bool = False

    def __post_init__(self) -> None:
        if not _ARCH_RE.match(str(self.architecture)):
            raise ConfigError(f"invalid binary architecture: {self.architecture!r}")
        if self.filesystem not in ("squashfs", "ext4-squashfs", "none"):
            raise ConfigError(f"unsupported binary filesystem: {self.filesystem!r}")
        if self.blocksize < 0:
            raise ConfigError("blocksize cannot be negative")


@dataclass(frozen=True)
class KernelSpec:
    """``config/linux/headers`` + kernel package/flavour declarations."""

    linux_packages: tuple[str, ...] = ("linux-image-amd64",)
    flavours: tuple[str, ...] = ()
    headers_packages: tuple[str, ...] = ()
    initrd: bool = True
    version: str = VERSION_NOT_CHECKED

    def __post_init__(self) -> None:
        pkgs = tuple(str(p) for p in self.linux_packages)
        if not pkgs or any(not _NAME_RE.match(p) for p in pkgs):
            raise ConfigError("linux_packages must be valid package names")
        object.__setattr__(self, "linux_packages", pkgs)
        object.__setattr__(self, "flavours", tuple(str(f) for f in self.flavours))
        object.__setattr__(self, "headers_packages", tuple(str(h) for h in self.headers_packages))
        if self.version == "":
            object.__setattr__(self, "version", VERSION_NOT_CHECKED)

    def to_dict(self) -> dict[str, object]:
        return {
            "linux_packages": list(self.linux_packages),
            "flavours": list(self.flavours),
            "headers_packages": list(self.headers_packages),
            "initrd": self.initrd,
            "version": self.version,
        }


@dataclass(frozen=True)
class BootOptions:
    """Bootloader and command-line inputs (``config/boot/``, ``config/bootloaders/``)."""

    bootloader: str = BOOT_UEFI
    timeout_seconds: int = 5
    cmdline: tuple[str, ...] = ("live", "quiet")
    live_media_mount: str = "/media/live"
    secure_boot: str = "NOT_CHECKED"
    graphical: bool = True

    def __post_init__(self) -> None:
        if self.bootloader not in BOOTLOADERS:
            raise ConfigError(f"bootloader must be one of {sorted(BOOTLOADERS)}")
        if not isinstance(self.timeout_seconds, int) or isinstance(self.timeout_seconds, bool):
            raise ConfigError("timeout_seconds must be an int")
        if self.timeout_seconds < 0 or self.timeout_seconds > 600:
            raise ConfigError("timeout_seconds is bounded to 0..600")
        args = tuple(str(a) for a in self.cmdline)
        for a in args:
            if any(ch in a for ch in "\n\r\0;|&`$()<>"):
                raise ConfigError(f"boot cmdline entry is not a plain parameter: {a!r}")
        object.__setattr__(self, "cmdline", args)
        if self.secure_boot not in ("NOT_CHECKED", "unenrolled", "signed", "disabled"):
            raise ConfigError("secure_boot must be a named state")
        if not str(self.live_media_mount).startswith("/"):
            raise ConfigError("live_media_mount must be an absolute path")

    def to_dict(self) -> dict[str, object]:
        return {
            "bootloader": self.bootloader,
            "timeout_seconds": self.timeout_seconds,
            "cmdline": list(self.cmdline),
            "live_media_mount": self.live_media_mount,
            "secure_boot": self.secure_boot,
            "graphical": self.graphical,
        }


@dataclass(frozen=True)
class HerizonComponent:
    """The proprietary layer's declared identity, kept separate from upstream."""

    name: str = "herizon-core"
    version: str = VERSION_NOT_CHECKED
    source_revision: str = VERSION_NOT_CHECKED
    license: str = "PROPRIETARY-HERIZON"
    redistribution_decision: str = "NOT_CHECKED"

    def __post_init__(self) -> None:
        if self.version == "":
            object.__setattr__(self, "version", VERSION_NOT_CHECKED)

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "version": self.version,
            "source_revision": self.source_revision,
            "license": self.license,
            "redistribution_decision": self.redistribution_decision,
        }


# --------------------------------------------------------------------------- #
# the config
# --------------------------------------------------------------------------- #

#: Which criteria a fingerprint can and cannot settle.  Kept as data so a report can
#: print it rather than paraphrase it.
NON_CERTIFIED_BY_FINGERPRINT: tuple[str, ...] = (
    "resolved_package_set: what apt/debootstrap actually selected for these declared "
    "areas, components and pins is only knowable from a build log",
    "artifact_digest: no ISO, squashfs or partition bytes exist to hash; the "
    "fingerprint is over inputs only",
    "bit_reproducibility: requires two 'lb build' runs from identical inputs compared "
    "byte-for-byte (diffoscope or equivalent), not one fingerprint",
    "toolchain_identity: live-build, debootstrap, squashfs-tools, grub and syslinux "
    "versions on the build host are reproducibility inputs and are unobserved here",
    "key_name_compatibility: whether every emitted LB_* name is read by the installed "
    "lb version requires 'lb config' + 'lb build' on that version",
    "boot_installer_behaviour: HZ-049, an actual VM boot",
    "no_secrets_in_image: requires the secret gate over a real built tree, not over "
    "the declared config alone",
)


@dataclass(frozen=True)
class ImageConfig:
    """Every declared input of one candidate ``lb build``, as data."""

    archive: ArchiveSpec
    bootstrap: BootstrapSpec
    binary: BinarySpec
    boot: BootOptions
    kernel: KernelSpec
    package_lists: tuple[PackageList, ...] = ()
    overlays: tuple[ConfigOverlay, ...] = ()
    herizon: HerizonComponent = field(default_factory=HerizonComponent)
    #: Free-text declared build environment (host distro + container base image digest).
    #: Declared, never observed: :meth:`build_environment_is_observed` says so.
    build_environment: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for label, value, expected in (
            ("archive", self.archive, ArchiveSpec),
            ("bootstrap", self.bootstrap, BootstrapSpec),
            ("binary", self.binary, BinarySpec),
            ("boot", self.boot, BootOptions),
            ("kernel", self.kernel, KernelSpec),
            ("herizon", self.herizon, HerizonComponent),
        ):
            if not isinstance(value, expected):
                raise ConfigError(f"{label} must be a {expected.__name__}")
        lists = tuple(self.package_lists)
        if any(not isinstance(pl, PackageList) for pl in lists):
            raise ConfigError("package_lists holds PackageList only")
        paths = [pl.path for pl in lists]
        if len(set(paths)) != len(paths):
            raise ConfigError("two package lists would render to the same config path")
        object.__setattr__(self, "package_lists", lists)
        ovl = tuple(self.overlays)
        if any(not isinstance(o, ConfigOverlay) for o in ovl):
            raise ConfigError("overlays holds ConfigOverlay only")
        opaths = [o.relative_path for o in ovl]
        if len(set(opaths)) != len(opaths):
            raise ConfigError("duplicate overlay path")
        object.__setattr__(self, "overlays", ovl)
        env = {}
        for key, value in dict(self.build_environment).items():
            if not re.fullmatch(r"[a-z0-9_][a-z0-9_.-]{0,63}", str(key)):
                raise ConfigError(f"invalid build_environment key: {key!r}")
            if not isinstance(value, str):
                raise ConfigError("build_environment values must be strings")
            env[str(key)] = value
        object.__setattr__(self, "build_environment", env)
        if self.bootstrap.architecture != self.binary.architecture:
            raise ConfigError(
                "bootstrap and binary architectures differ; a cross-arch image is a "
                "different declared input set and must say so explicitly elsewhere"
            )

    # -- rendering ---------------------------------------------------------- #

    def to_config_tree(self) -> dict[str, str]:
        """The declared ``config/`` tree: relative path -> exact text.

        Pure function; :meth:`write` is the only thing that touches a filesystem.
        """
        tree: dict[str, str] = {}
        a = self.archive
        tree["config/archive/archive.conf"] = _env_block(
            {
                "DISTRIBUTION": a.distribution,
                "PARENT_DISTRIBUTION": a.parent_distribution,
                "ARCHIVE_AREAS": " ".join(a.areas),
                "ARCHIVE_COMPONENTS": " ".join(a.components),
                "MIRROR_BINARY": a.mirror_binary,
                "MIRROR_SECURITY": a.mirror_security,
                "MIRROR_UPDATES": a.mirror_updates,
                "ARCHIVE_DIRECTORY": a.archivedir,
                "BACKPORTS": "true" if a.backports else "false",
            }
        )
        b = self.bootstrap
        tree["config/bootstrap/bootstrap.conf"] = _env_block(
            {
                "BOOTSTRAP": b.bootstrap,
                "ARCHITECTURES": b.architecture,
                "PARENT_ARCHITECTURE": b.parent_architecture,
                "MIRROR_BOOTSTRAP": b.mirror,
                "BOOTSTRAP_DISTRIBUTION": b.distribution,
                "BOOTSTRAP_VARIANTS": " ".join(b.variants),
                "BOOTSTRAP_INCLUDE": ",".join(b.include),
                "DEBIAN_BOOTSTRAP_KEYRING_PACKAGES": " ".join(b.keyring_packages),
            }
        )
        bi = self.binary
        tree["config/binary/binary.conf"] = _env_block(
            {
                "BINARY_ARCHITECTURE": bi.architecture,
                "BINARY_FILESYSTEM": bi.filesystem,
                "BINARY_BLOCKSIZE": str(bi.blocksize) if bi.blocksize else "",
                "BUILD_BOOTABLE": "true" if bi.bootable else "false",
                "BUILD_CDIMGEN": "true" if bi.hybrid else "false",
                "PERSISTENCE": "true" if bi.persistent else "false",
            }
        )
        bo = self.boot
        tree["config/boot/boot.conf"] = _env_block(
            {
                "BOOTLOADER": bo.bootloader,
                "BOOT_TIMEOUT": str(bo.timeout_seconds),
                "BOOT_APPEND": " ".join(bo.cmdline),
                "BOOT_GRAPHICAL": "true" if bo.graphical else "false",
                "LIVE_MEDIA_MOUNT_POINT": bo.live_media_mount,
                "SECURE_BOOT": bo.secure_boot,
            }
        )
        tree["config/boot/timeout"] = f"{bo.timeout_seconds}\n"
        k = self.kernel
        tree["config/linux/kernel/packages"] = "".join(p + "\n" for p in k.linux_packages)
        tree["config/linux/kernel/flavour"] = "".join(f + "\n" for f in k.flavours)
        tree["config/linux/kernel/version"] = k.version + "\n"
        tree["config/architectures/config"] = _env_block(
            {"ARCHITECTURE": self.bootstrap.architecture, "BINARY_ARCHITECTURE": self.binary.architecture}
        )
        tree["config/herizon/component"] = _env_block(
            {
                "HERIZON_COMPONENT": self.herizon.name,
                "HERIZON_VERSION": self.herizon.version,
                "HERIZON_SOURCE_REVISION": self.herizon.source_revision,
                "HERIZON_LICENSE": self.herizon.license,
                "REDISTRIBUTION_DECISION": self.herizon.redistribution_decision,
            }
        )
        tree["config/build/environment"] = _env_block(dict(self.build_environment))
        for pl in self.package_lists:
            tree[pl.path] = pl.to_text()
        for o in self.overlays:
            if o.relative_path in tree:
                raise ConfigError(f"overlay {o.relative_path!r} collides with a generated config file")
            tree[o.relative_path] = o.content
        return tree

    def write(self, root) -> list:
        """Materialise the declared tree under ``root`` and return the written paths.

        ``root`` is caller-supplied and disposable (a test ``tmp_path``); nothing here
        resolves it, follows symlinks, or writes outside it.
        """
        base = Path(root)
        written: list[str] = []
        for rel, text in sorted(self.to_config_tree().items()):
            target = base / Path(*rel.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            written.append(rel)
        toolchain = base / f"{BUILD_SYSTEM}.toolchain"
        toolchain.write_text(
            f"{BUILD_TOOL} version={BUILD_TOOL_VERSION}\n"
            "# NOT_CHECKED: this line records that the toolchain was never observed.\n",
            encoding="utf-8",
            newline="\n",
        )
        written.append(f"{BUILD_SYSTEM}.toolchain")
        return written

    # -- identity of the inputs -------------------------------------------- #

    def declared_input_view(self) -> dict[str, object]:
        """The canonicalized input set the fingerprint is computed over."""
        tree = self.to_config_tree()
        return {
            "schema_version": IMAGE_CONFIG_SCHEMA_VERSION,
            "build_system": BUILD_SYSTEM,
            "build_tool": BUILD_TOOL,
            "build_tool_version": BUILD_TOOL_VERSION,
            "archive": self.archive.to_dict(),
            "bootstrap": self.bootstrap.to_dict(),
            "binary": {
                "architecture": self.binary.architecture,
                "filesystem": self.binary.filesystem,
                "blocksize": self.binary.blocksize,
                "bootable": self.binary.bootable,
                "hybrid": self.binary.hybrid,
                "persistent": self.binary.persistent,
            },
            "boot": self.boot.to_dict(),
            "kernel": self.kernel.to_dict(),
            "herizon": self.herizon.to_dict(),
            "build_environment": dict(self.build_environment),
            "package_lists": [pl.to_dict() for pl in self.package_lists],
            "overlays": [o.to_dict() for o in self.overlays],
            "rendered_tree": {k: canonical_digest(v) for k, v in sorted(tree.items())},
        }

    def fingerprint(self) -> str:
        """``sha256:<hex>`` over the declared inputs.

        Read together with :data:`NON_CERTIFIED_BY_FINGERPRINT`: two equal fingerprints
        mean two builds were *offered* the same declared inputs.  It is not a statement
        about the bytes produced, and it does not include the unobserved toolchain.
        """
        return canonical_digest(self.declared_input_view())

    def unpinned_packages(self) -> tuple[PackagePin, ...]:
        out: list[PackagePin] = []
        for pl in self.package_lists:
            out.extend(pl.unpinned())
        if self.kernel.version == VERSION_NOT_CHECKED:
            out.extend(PackagePin(name=p, version=VERSION_NOT_CHECKED) for p in self.kernel.linux_packages)
        return tuple(out)

    def package_pins(self) -> tuple[PackagePin, ...]:
        """Every declared package pin across lists and the kernel, in stable order."""
        out: list[PackagePin] = [
            PackagePin(name=p, version=self.kernel.version) for p in self.kernel.linux_packages
        ]
        for pl in self.package_lists:
            out.extend(pl.packages)
        return tuple(sorted(out, key=lambda p: (p.name, p.version)))

    def build_environment_is_observed(self) -> AvailabilityState:
        """The build environment is *declared* here, never measured."""
        return AvailabilityState.NOT_CHECKED

    # -- gates -------------------------------------------------------------- #

    def declared_criteria(self) -> tuple[DeclaredCriterion, ...]:
        return declared_criteria(self)


@dataclass(frozen=True)
class DeclaredCriterion:
    """One HZ-048 sub-claim, with the state it can honestly reach from declared data."""

    criterion: str
    state: AvailabilityState
    evidence: str
    blocker: str = ""

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "criterion": self.criterion,
            "state": self.state.value,
            "evidence": self.evidence,
        }
        if self.blocker:
            out["blocker"] = self.blocker
        return out


def _criterion(name: str, state: AvailabilityState, evidence: str, blocker: str = "") -> DeclaredCriterion:
    return DeclaredCriterion(criterion=name, state=state, evidence=evidence, blocker=blocker)


def declared_criteria(config: ImageConfig) -> tuple[DeclaredCriterion, ...]:
    """Per-criterion state reachable *without* running a build.

    ``PASS`` is not in this vocabulary for the build-dependent rows; the ladder
    (:class:`li.hz.availability.AvailabilityState`) only offers ``NOT_CHECKED``, which
    §13 non-negotiable #3 forbids rendering as success.
    """
    unpinned = config.unpinned_packages()
    blocker = "requires an actual 'lb build' run on the qualified host"
    return (
        _criterion(
            "inputs_declared",
            AvailabilityState.AVAILABLE,
            f"fingerprint={config.fingerprint()} over {len(config.to_config_tree())} config files",
        ),
        _criterion(
            "package_versions_pinned",
            AvailabilityState.DEGRADED if unpinned else AvailabilityState.AVAILABLE,
            f"{len(unpinned)} unpinned package(s) of {len(config.package_pins())} declared",
            "" if not unpinned else "unpinned names resolve to whatever the mirror holds at build time",
        ),
        _criterion(
            "license_inventory",
            AvailabilityState.NOT_CHECKED,
            "generated by li.image.sbom over this declared set",
            "SBOM coverage is only as good as the declared license data; see sbom_gate",
        ),
        _criterion(
            "no_secrets_in_image",
            AvailabilityState.NOT_CHECKED,
            "li.image.secretscan is the gate and it is unit-proven over a tree",
            blocker + "; the gate must run over the built tree, not over this config",
        ),
        _criterion(
            "machine_identity_at_install",
            AvailabilityState.NOT_CHECKED,
            "li.image.identity generates at install and the template carries no value",
            blocker + " and an actual first boot to prove the installer ran the generator",
        ),
        _criterion(
            "resolved_package_set",
            AvailabilityState.NOT_CHECKED,
            "declared areas/components only",
            blocker,
        ),
        _criterion(
            "artifact_digest",
            AvailabilityState.NOT_CHECKED,
            "no artifact exists",
            blocker,
        ),
        _criterion(
            "bit_reproducibility",
            AvailabilityState.NOT_CHECKED,
            "fingerprint equality covers declared inputs only",
            "requires two 'lb build' runs from identical inputs and a byte comparison",
        ),
        _criterion(
            "toolchain_identity",
            AvailabilityState.NOT_CHECKED,
            f"build_tool_version={BUILD_TOOL_VERSION}",
            blocker,
        ),
        _criterion(
            "boot_installer",
            AvailabilityState.NOT_CHECKED,
            "HZ-049 owns VM evidence",
            "requires an actual VM boot/install/reboot observation",
        ),
    )


@dataclass(frozen=True)
class ImageAcceptance:
    """The honest HZ-048 acceptance summary: what is settled and what is not."""

    fingerprint: str
    criteria: tuple[DeclaredCriterion, ...]
    non_certified: tuple[str, ...] = NON_CERTIFIED_BY_FINGERPRINT

    @property
    def state(self) -> AvailabilityState:
        """``NOT_CHECKED`` unless *every* criterion is settled.

        Because the build-dependent rows can never settle without a build, this is
        ``NOT_CHECKED`` for any configuration produced on this workstation.  A future
        real build replaces the rows; it does not reinterpret them.
        """
        states = {c.state for c in self.criteria}
        if states == {AvailabilityState.AVAILABLE}:
            return AvailabilityState.AVAILABLE
        if AvailabilityState.NOT_CHECKED in states:
            return AvailabilityState.NOT_CHECKED
        return AvailabilityState.DEGRADED

    @property
    def open_blockers(self) -> tuple[str, ...]:
        return tuple(f"{c.criterion}: {c.blocker}" for c in self.criteria if c.blocker)

    def to_dict(self) -> dict[str, object]:
        return {
            "fingerprint": self.fingerprint,
            "state": self.state.value,
            "criteria": [c.to_dict() for c in self.criteria],
            "non_certified_by_fingerprint": list(self.non_certified),
            "open_blockers": list(self.open_blockers),
        }


def acceptance_verdict(config: ImageConfig) -> ImageAcceptance:
    return ImageAcceptance(
        fingerprint=config.fingerprint(), criteria=declared_criteria(config)
    )


@dataclass(frozen=True)
class InputDrift:
    """Difference between two declared input sets (HZ-048 negative control)."""

    before: str
    after: str
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[str, ...]

    @property
    def drifted(self) -> bool:
        return bool(self.added or self.removed or self.changed or self.before != self.after)

    def to_dict(self) -> dict[str, object]:
        return {
            "before": self.before,
            "after": self.after,
            "added": list(self.added),
            "removed": list(self.removed),
            "changed": list(self.changed),
            "drifted": self.drifted,
        }


def compare_input_fingerprints(before: ImageConfig, after: ImageConfig) -> InputDrift:
    """Explain a fingerprint difference, or admit it is unexplained."""
    bt = before.to_config_tree()
    at = after.to_config_tree()
    added = tuple(sorted(set(at) - set(bt)))
    removed = tuple(sorted(set(bt) - set(at)))
    changed = tuple(
        sorted(k for k in set(bt) & set(at) if canonical_digest(bt[k]) != canonical_digest(at[k]))
    )
    return InputDrift(
        before=before.fingerprint(),
        after=after.fingerprint(),
        added=added,
        removed=removed,
        changed=changed,
    )


def _env_block(values: Mapping[str, str]) -> str:
    lines = [f"# declared input for {BUILD_SYSTEM}; rendered by li/image/config.py"]
    for key in sorted(values):
        value = values[key]
        if value == "":
            lines.append(f"# unset {key}")
            continue
        lines.append(f'export {key.upper()}="{value}"')
    return "\n".join(lines) + "\n"


def herizon_developer_candidate(
    *,
    distribution: str = "trixie",
    architecture: str = "amd64",
    mirror: str = "http://deb.debian.org/debian",
    herizon_version: str = VERSION_NOT_CHECKED,
) -> ImageConfig:
    """The declared P7 developer-image candidate this lane is pointed at.

    Values here are *declarations by this repository*, not measurements: the
    distribution/architecture/mirror choice is HZ-044's decision recorded in
    ``docs/portfolio/LINUX_SPEC.md`` and the kernel version is deliberately unpinned
    because nothing on this box has resolved it.
    """
    core = PackageList(
        name="herizon-core",
        stage=CHROOT_STAGE,
        packages=(
            PackagePin(name="herizon-core", version=herizon_version),
            PackagePin(name="herizon-desktop", version=herizon_version),
            PackagePin(name="sudo", version="1.9.15p5-1"),
        ),
    )
    ai = PackageList(
        name="herizon-ai",
        stage=CHROOT_STAGE,
        packages=(
            PackagePin(name="python3", version="3.12.5-1"),
            # The runtime actually used at build time is unresolved here; a guessed
            # version would be worse than no version.
            PackagePin(name="herizon-model-runtime", version=VERSION_NOT_CHECKED),
        ),
    )
    live = PackageList(
        name="herizon-live",
        stage=BINARY_STAGE,
        packages=(
            PackagePin(name="live-boot", version="1:20240606"),
            PackagePin(name="calamares", version=VERSION_NOT_CHECKED),
        ),
    )
    return ImageConfig(
        archive=ArchiveSpec(
            distribution=distribution,
            areas=ARCHIVE_AREAS_DEFAULT,
            components=("main",),
            mirror_binary=mirror,
            mirror_security="https://security.debian.org/debian-security",
        ),
        bootstrap=BootstrapSpec(
            architecture=architecture, mirror=mirror, distribution=distribution,
            keyring_packages=("debian-archive-keyring",),
        ),
        binary=BinarySpec(architecture=architecture),
        boot=BootOptions(bootloader=BOOT_UEFI, cmdline=("live", "quiet", "herizon.firstboot=identity")),
        kernel=KernelSpec(linux_packages=("linux-image-amd64",)),
        package_lists=(core, ai, live),
        overlays=(
            ConfigOverlay(
                relative_path="config/includes.chroot/etc/herizon/first-boot.conf",
                content="# identity is generated at install; see li/image/identity.py\n",
            ),
            ConfigOverlay(
                relative_path="config/hooks/normal/0900-herizon-identity.hook.chroot",
                content="#!/bin/sh\nset -eu\n# installs the template only; generates no value\n",
            ),
        ),
        herizon=HerizonComponent(version=herizon_version),
        build_environment={"declared_host_family": "debian-12-container", "declared_host": "unmeasured"},
    )
