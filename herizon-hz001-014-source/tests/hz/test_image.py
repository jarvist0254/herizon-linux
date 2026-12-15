"""HZ-048 and HZ-051 — the Herizon OS image lane (Qwen lane, P7 → G7).

    HZ-048 "Reproducible image build from declared inputs (live-build candidate;
          SBOM/license inventory; no secrets in image; machine identity generated at
          install)."
    HZ-051 "Signed update + rollback chain (manifests, keys, expiry/revocation,
          data-migration compat)."

Everything here is offline and writes only under ``tmp_path``.  No test in this file
runs ``lb``, ``docker``, a VM, a package manager, or a network call; the lane's
``no_network``-style rule is honoured by construction (nothing in ``li/image`` imports a
socket).  The inherited ``state/``, ``workspaces/``, ``logs/`` and ``results/`` roots are
never a target — and one test below asserts that key material refused into those roots
is *rejected*, not silently relocated.

Reading the assertions: a rule is only proven by a *discriminating* pair.  Wherever a
test asserts a refusal, the neighbouring assertion accepts the minimal change that makes
the input legal.  A test that only proves "the code says no" proves nothing.

The signing scheme actually implemented is ``hmac-sha256``; asymmetric signing is
``NOT_CHECKED`` and asserted as such here (``test_ed25519_is_named_and_not_checked``,
``test_a_requirement_for_asymmetric_cannot_be_satisfied_by_hmac``).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Sequence

import pytest

from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState
from li.hz.values import canonical_digest
from li.image import chain as hz_chain
from li.image import config as hz_config
from li.image import identity as hz_identity
from li.image import sbom as hz_sbom
from li.image import secretscan as hz_secretscan
from li.image import signing as hz_signing

REPO_ROOT = Path(__file__).resolve().parents[2]
NOW = "2026-09-24T00:00:00+00:00"
PAST = "2026-09-01T00:00:00+00:00"
FUTURE = "2027-06-01T00:00:00+00:00"

# A 44-char mixed-alphabet base64 run used as the "real secret" positive control.
SEEDED_SECRET = "R4nd0mBaSe64LookingKey-7fGhIjKlMnOpQrStUvWx"
SEEDED_OPENAI = "sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
# A real SHA-256 in the digest shape the false-positive control depends on.
BENIGN_SHA256 = hashlib.sha256(b"herizon-reproducible-image").hexdigest()
BENIGN_SHA1 = hashlib.sha1(b"git-object").hexdigest()


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def write_file(root: Path, relative: str, text: str) -> Path:
    target = root / Path(*relative.split("/"))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8", newline="\n")
    return target


def declared_package(name: str, version: str) -> hz_config.PackagePin:
    return hz_config.PackagePin(name=name, version=version)


def minimal_config(
    *,
    packages: Sequence[tuple[str, str]] = (("sudo", "1.9.15p5-1"),),
    kernel_version: str = "6.1.52-1",
    distribution: str = "trixie",
    mirror: str = "http://deb.debian.org/debian",
    architecture: str = "amd64",
    cmdline: tuple[str, ...] = ("live", "quiet"),
    overlays: tuple[hz_config.ConfigOverlay, ...] = (),
) -> hz_config.ImageConfig:
    """A small, fully-declared configuration that tests can vary one field of."""
    return hz_config.ImageConfig(
        archive=hz_config.ArchiveSpec(distribution=distribution, mirror_binary=mirror),
        bootstrap=hz_config.BootstrapSpec(architecture=architecture, mirror=mirror, distribution=distribution),
        binary=hz_config.BinarySpec(architecture=architecture),
        boot=hz_config.BootOptions(cmdline=cmdline),
        kernel=hz_config.KernelSpec(version=kernel_version),
        package_lists=(
            hz_config.PackageList(
                name="herizon",
                stage=hz_config.CHROOT_STAGE,
                packages=tuple(declared_package(n, v) for n, v in packages),
            ),
        ),
        overlays=overlays,
    )


def make_key(tmp_path: Path, key_id: str) -> hz_signing.SigningKey:
    key_dir = tmp_path / "keys"
    key_dir.mkdir(parents=True, exist_ok=True)
    key, _path = hz_signing.generate_signing_key(key_dir, key_id)
    return key


def valid_ring(*key_ids: str, not_after: str | None = FUTURE) -> hz_signing.KeyRing:
    return hz_signing.KeyRing(
        records={key_id: hz_signing.KeyRecord(key_id=key_id, not_after=not_after) for key_id in key_ids}
    )


def policy(now: str = NOW, **kw: Any) -> hz_signing.VerificationPolicy:
    return hz_signing.VerificationPolicy(now=now, **kw)


def manifest(
    *,
    version: int = 2,
    predecessor: str,
    schema_version: int = 1,
    steps: Sequence[hz_chain.MigrationStep] = (),
    known_good: bool = False,
    expires_at: str | None = None,
    channel: str = "developer",
    name: str | None = None,
) -> hz_chain.UpdateManifest:
    return hz_chain.UpdateManifest(
        version=version,
        name=name or f"herizon-0-{version}.0",
        predecessor_digest=predecessor,
        artifact_digest="sha256:" + hashlib.sha256(f"artifact-{version}".encode("utf-8")).hexdigest(),
        schema_version=schema_version,
        migrations=tuple(steps),
        channel=channel,
        issued_at=PAST,
        expires_at=expires_at,
        known_good=known_good,
    )


def sign(manifest_value: hz_chain.UpdateManifest, key: hz_signing.SigningKey) -> hz_signing.SignedManifest:
    return hz_signing.sign_manifest(manifest_value.to_payload(), key, channel=manifest_value.channel, signed_at=PAST)


def user_state(root: Path, schema_version: int = 1) -> hz_chain.UserDataState:
    return hz_chain.UserDataState(
        digest=hz_chain.digest_tree(root), schema_version=schema_version, observed_at=NOW
    )


# =========================================================================== #
# HZ-048 · config.py — declared inputs and their fingerprint
# =========================================================================== #


class TestDeclaredInputs:
    def test_the_rendered_tree_has_the_live_build_layout(self) -> None:
        tree = hz_config.herizon_developer_candidate().to_config_tree()
        for expected in (
            "config/archive/archive.conf",
            "config/bootstrap/bootstrap.conf",
            "config/binary/binary.conf",
            "config/boot/boot.conf",
            "config/package-lists/herizon-core.list.chroot",
            "config/architectures/config",
            "config/linux/kernel/packages",
        ):
            assert expected in tree, expected
        assert tree["config/archive/archive.conf"].count("export ") >= 4

    def test_fingerprint_is_reproducible_for_the_same_declared_inputs(self) -> None:
        first = minimal_config()
        second = minimal_config()
        assert first.fingerprint() == second.fingerprint()
        assert first.fingerprint().startswith("sha256:")
        assert first.declared_input_view()["build_system"] == hz_config.BUILD_SYSTEM

    @pytest.mark.parametrize(
        "field,value",
        [
            ("distribution", "bookworm"),
            ("mirror", "http://mirror.example.org/debian"),
            ("architecture", "arm64"),
            ("kernel_version", "6.1.55-1"),
        ],
    )
    def test_one_declared_input_change_moves_the_fingerprint(self, field: str, value: str) -> None:
        base = minimal_config()
        changed = minimal_config(**{field: value})
        assert base.fingerprint() != changed.fingerprint()

    def test_every_declared_input_axis_moves_the_fingerprint(self) -> None:
        base = minimal_config()
        variants = {
            "distribution": minimal_config(distribution="bookworm"),
            "mirror": minimal_config(mirror="http://mirror.example.org/debian"),
            "architecture": minimal_config(architecture="arm64"),
            "package-version": minimal_config(packages=(("sudo", "1.9.13p3-1"),)),
            "package-added": minimal_config(packages=(("sudo", "1.9.15p5-1"), ("curl", "8.5.0-2"))),
            "kernel-version": minimal_config(kernel_version="6.1.55-1"),
            "boot-cmdline": minimal_config(cmdline=("live", "quiet", "systemd.unit=herizon.target")),
            "overlay": minimal_config(overlays=(hz_config.ConfigOverlay(
                relative_path="config/includes.chroot/etc/herizon/motd", content="Herizon OS\n"
            ),)),
        }
        for label, variant in variants.items():
            assert base.fingerprint() != variant.fingerprint(), label
        # control: an untouched rebuild is identical
        assert base.fingerprint() == minimal_config().fingerprint()

    def test_the_config_tree_can_be_written_and_reread(self, tmp_path: Path) -> None:
        written = minimal_config().write(tmp_path / "build")
        assert "config/archive/archive.conf" in written
        body = (tmp_path / "build" / "config" / "archive" / "archive.conf").read_text(encoding="utf-8")
        assert 'export DISTRIBUTION="trixie"' in body
        toolchain = (tmp_path / "build" / "live-build.toolchain").read_text(encoding="utf-8")
        assert hz_config.BUILD_TOOL_VERSION in toolchain

    def test_drift_between_two_configs_is_explained_not_just_detected(self) -> None:
        base = minimal_config()
        moved = minimal_config(packages=(("sudo", "1.9.15p5-1"), ("curl", "8.5.0-2")))
        drift = hz_config.compare_input_fingerprints(base, moved)
        assert drift.drifted is True
        assert drift.added == ()  # the package list is one file, its content changed
        assert drift.changed == ("config/package-lists/herizon.list.chroot",)
        assert hz_config.compare_input_fingerprints(base, minimal_config()).drifted is False

    def test_toolchain_version_is_declared_as_unobserved(self) -> None:
        assert hz_config.BUILD_TOOL_VERSION == hz_config.VERSION_NOT_CHECKED
        verdict = hz_config.acceptance_verdict(minimal_config())
        assert verdict.state is AvailabilityState.NOT_CHECKED
        assert any("lb build" in row for row in hz_config.NON_CERTIFIED_BY_FINGERPRINT)
        assert any("bit_reproducibility" in row for row in hz_config.NON_CERTIFIED_BY_FINGERPRINT)

    def test_no_build_dependent_criterion_can_report_available(self) -> None:
        rows = {c.criterion: c for c in hz_config.declared_criteria(minimal_config())}
        for name in (
            "resolved_package_set",
            "artifact_digest",
            "bit_reproducibility",
            "toolchain_identity",
            "boot_installer",
            "no_secrets_in_image",
            "machine_identity_at_install",
        ):
            assert rows[name].state is AvailabilityState.NOT_CHECKED, name
            assert rows[name].blocker, name
        # control: the rows that ARE settled from declared data are settled
        assert rows["inputs_declared"].state is AvailabilityState.AVAILABLE

    def test_unpinned_declared_package_degrades_rather_than_passes(self) -> None:
        config = minimal_config(packages=(("sudo", "1.9.15p5-1"), ("herizon-core", "")))
        rows = {c.criterion: c for c in hz_config.declared_criteria(config)}
        assert rows["package_versions_pinned"].state is AvailabilityState.DEGRADED
        assert [p.name for p in config.unpinned_packages()] == ["herizon-core"]
        # control
        clean = minimal_config()
        assert {c.criterion: c for c in hz_config.declared_criteria(clean)}["package_versions_pinned"].state is AvailabilityState.AVAILABLE

    def test_an_empty_version_becomes_not_checked_instead_of_a_guess(self) -> None:
        pin = hz_config.PackagePin(name="curl", version="")
        assert pin.version == hz_config.VERSION_NOT_CHECKED
        assert pin.version_is_declared is False
        assert hz_config.PackagePin(name="curl", version="8.5.0-2").version_is_declared is True

    def test_the_build_environment_is_declared_and_says_so(self) -> None:
        config = minimal_config()
        assert config.build_environment_is_observed() is AvailabilityState.NOT_CHECKED
        assert config.declared_input_view()["build_environment"] == {}

    def test_declaring_a_secret_into_the_config_tree_is_refused(self) -> None:
        with pytest.raises(hz_config.ConfigError, match="secret gate"):
            hz_config.ConfigOverlay(
                relative_path="config/includes.chroot/etc/herizon/gateway.conf",
                content=f"gateway_token={SEEDED_OPENAI}\n",
            )
        # control: a digest in the same position is ordinary declared data
        ok = hz_config.ConfigOverlay(
            relative_path="config/includes.chroot/etc/herizon/pin.conf",
            content=f"source_hash={BENIGN_SHA256}\n",
        )
        assert ok.digest.startswith("sha256:")

    def test_live_build_credential_files_cannot_be_declared_at_all(self) -> None:
        for path in ("config/archives/herizon.binary.key", "config/archives/herizon.authentication"):
            with pytest.raises(hz_config.ConfigError, match="credential-bearing"):
                hz_config.ConfigOverlay(relative_path=path, content="x\n")

    def test_a_mirror_url_with_embedded_credentials_is_refused(self) -> None:
        with pytest.raises(hz_config.ConfigError, match="credentials"):
            hz_config.ArchiveSpec(distribution="trixie", mirror_binary="http://user:pw@deb.example.org/debian")
        # control
        assert hz_config.ArchiveSpec(distribution="trixie", mirror_binary="http://deb.example.org/debian")

    def test_shell_metacharacters_cannot_enter_the_boot_command_line(self) -> None:
        with pytest.raises(hz_config.ConfigError, match="plain parameter"):
            hz_config.BootOptions(cmdline=("live", "init=/bin/sh;rm -rf /"))
        # control
        assert hz_config.BootOptions(cmdline=("live", "init=/bin/sh")).cmdline == ("live", "init=/bin/sh")

    def test_cross_architecture_declaration_is_refused_rather_than_averaged(self) -> None:
        base = minimal_config()
        with pytest.raises(hz_config.ConfigError, match="architectures differ"):
            base.__class__(
                **{
                    **_config_kwargs(base),
                    "bootstrap": hz_config.BootstrapSpec(architecture="arm64", mirror="http://deb.example.org/debian"),
                }
            )

    def test_overlay_cannot_shadow_a_generated_config_file(self) -> None:
        with pytest.raises(hz_config.ConfigError, match="collides"):
            minimal_config(
                overlays=(hz_config.ConfigOverlay(relative_path="config/boot/timeout", content="999\n"),)
            ).to_config_tree()

    def test_paths_escaping_the_config_tree_are_refused(self) -> None:
        for bad in ("../etc/passwd", "config/../../windows/win.ini", "/etc/herizon.conf"):
            with pytest.raises(hz_config.ConfigError):
                hz_config.ConfigOverlay(relative_path=bad, content="x\n")

    def test_the_written_config_tree_itself_passes_the_secret_gate(self, tmp_path: Path) -> None:
        """HZ-048's two clauses checked against each other on the real artifact."""
        config = hz_config.herizon_developer_candidate()
        written = config.write(tmp_path / "image-config")
        report = hz_secretscan.scan_tree(tmp_path / "image-config")
        assert report.files_scanned == len(written)
        assert hz_secretscan.gate(report).passed is True, report.locations()
        assert report.coverage_complete is True
        # control: the same tree with a live credential dropped into an overlay is denied
        write_file(
            tmp_path / "image-config",
            "config/includes.chroot/etc/herizon/providers.env",
            f"LINE_CHANNEL_ACCESS_TOKEN={SEEDED_OPENAI}\n",
        )
        denied = hz_secretscan.scan_tree(tmp_path / "image-config")
        assert hz_secretscan.gate(denied).state is AvailabilityState.DENIED
        assert SEEDED_OPENAI not in json.dumps(denied.to_dict())

    def test_duplicate_package_in_one_list_is_refused(self) -> None:
        with pytest.raises(hz_config.ConfigError, match="duplicate package"):
            hz_config.PackageList(
                name="herizon",
                stage=hz_config.CHROOT_STAGE,
                packages=(declared_package("sudo", "1.9.15p5-1"), declared_package("sudo", "1.9.13p3-1")),
            )


def _config_kwargs(config: hz_config.ImageConfig) -> dict[str, object]:
    return {
        "archive": config.archive,
        "bootstrap": config.bootstrap,
        "binary": config.binary,
        "boot": config.boot,
        "kernel": config.kernel,
        "package_lists": config.package_lists,
        "overlays": config.overlays,
        "herizon": config.herizon,
        "build_environment": config.build_environment,
    }


# =========================================================================== #
# HZ-048 · sbom.py — inventory, licenses, and the refusal to invent
# =========================================================================== #


class TestSbom:
    def seeded_document(self) -> hz_sbom.SbomDocument:
        config = minimal_config(
            packages=(
                ("sudo", "1.9.15p5-1"),
                ("libssl3", "3.0.11-1"),
                ("herizon-core", ""),  # the seeded unknown: declared, no version
            ),
            kernel_version="6.1.52-1",
        )
        return hz_sbom.sbom_for_config(
            config,
            license_map={"sudo": ("MIT",), "libssl3": ("Apache-2.0",), "linux-image-amd64": ("GPL-2.0-only",)},
            supplier_map={"sudo": "Debian sudo maintainers"},
            product_version="0.9.0",
            generated_at=NOW,
        )

    def test_cyclonedx_shape_carries_the_required_fields(self) -> None:
        document = self.seeded_document()
        blob = document.to_json()
        assert blob["bomFormat"] == hz_sbom.BOM_FORMAT
        assert blob["specVersion"] == hz_sbom.SPEC_VERSION
        assert blob["serialNumber"].startswith("urn:uuid:")
        component = next(c for c in blob["components"] if c["name"] == "sudo")
        for field in ("bom-ref", "version", "licensesDeclared", "supplier"):
            assert field in component, field
        assert component["bom-ref"] == "herizon:declared:sudo@1.9.15p5-1"
        assert component["licensesDeclared"] == ["MIT"]
        assert component["supplier"] == {"name": "Debian sudo maintainers"}
        assert component["evidence"]["identity"][0]["conclusion"] == hz_sbom.DECLARED

    def test_a_package_with_no_version_is_not_checked_and_never_guessed(self) -> None:
        document = self.seeded_document()
        core = document.by_name("herizon-core")[0]
        assert core.version == hz_sbom.NOT_CHECKED
        assert core.evidence == hz_sbom.NOT_CHECKED
        assert core.version_is_known is False
        assert "not inferred" in core.reason
        rendered = json.dumps(core.to_json())
        # the refusal to invent is observable in the bytes, not just the object
        assert '"0.0.0"' not in rendered
        assert '"latest"' not in rendered.lower()
        assert '"1.0"' not in rendered
        # controls: the versioned neighbours keep their declared version
        assert document.by_name("sudo")[0].version == "1.9.15p5-1"

    def test_declared_and_observed_are_never_blurred(self) -> None:
        document = self.seeded_document()
        counts = document.counts_by_evidence()
        assert counts == {"declared": 3, "observed": 0, "NOT_CHECKED": 1}
        assert document.components  # declared rows carry no "observed" marker
        observed = hz_sbom.Component(
            name="libssl3", version="3.0.13-1", evidence=hz_sbom.OBSERVED, licenses_declared=("Apache-2.0",)
        )
        merged = hz_sbom.sbom_for_config(
            minimal_config(packages=(("libssl3", "3.0.11-1"),), kernel_version="6.1.52-1"),
            license_map={"libssl3": ("Apache-2.0",)},
            observed=(observed,),
            generated_at=NOW,
        )
        # both rows survive: one declared, one observed, different versions and refs
        rows = sorted((c.evidence, c.version, c.bom_ref) for c in merged.by_name("libssl3"))
        assert [r[:2] for r in rows] == [(hz_sbom.DECLARED, "3.0.11-1"), (hz_sbom.OBSERVED, "3.0.13-1")]
        assert len({r[2] for r in rows}) == 2, "declared and observed must not share a bom-ref"
        assert hz_sbom.cross_check(merged).version_conflicts

    def test_canonical_digest_is_over_content_not_wall_clock(self) -> None:
        config = minimal_config(packages=(("sudo", "1.9.15p5-1"),), kernel_version="6.1.52-1")
        licenses = {"sudo": ("MIT",), "linux-image-amd64": ("GPL-2.0-only",)}
        first = hz_sbom.sbom_for_config(config, license_map=licenses, generated_at=NOW)
        later = hz_sbom.sbom_for_config(config, license_map=licenses, generated_at=PAST)
        assert first.digest() == later.digest()
        assert first.serial_number == later.serial_number
        moved = hz_sbom.sbom_for_config(
            minimal_config(packages=(("sudo", "1.9.16p1-1"),), kernel_version="6.1.52-1"),
            license_map=licenses,
            generated_at=NOW,
        )
        assert first.digest() != moved.digest()

    def test_an_unknown_license_becomes_noassertion_not_a_guess(self) -> None:
        component = hz_sbom.component_for_pin(hz_config.PackagePin("curl", "8.5.0-2"))
        assert component.licenses_declared == (hz_sbom.LICENSE_NOT_CHECKED,)
        assert component.license_is_known is False
        assert component.to_json()["licenses"] == [{"license": {"name": hz_sbom.LICENSE_NOT_CHECKED}}]

    def test_the_gate_refuses_to_pass_while_versions_are_unknown(self) -> None:
        verdict = hz_sbom.gate(self.seeded_document())
        assert verdict.state is AvailabilityState.NOT_CHECKED
        assert verdict.passed is False
        assert any(off.startswith("herizon-core") for off in verdict.offenders)
        # control: the same inventory with the version declared passes
        fixed = hz_sbom.sbom_for_config(
            minimal_config(
                packages=(("sudo", "1.9.15p5-1"), ("libssl3", "3.0.11-1"), ("herizon-core", "0.9.0")),
                kernel_version="6.1.52-1",
            ),
            license_map={
                "sudo": ("MIT",),
                "libssl3": ("Apache-2.0",),
                "herizon-core": ("PROPRIETARY-HERIZON",),
                "linux-image-amd64": ("GPL-2.0-only",),
            },
            generated_at=NOW,
        )
        passed = hz_sbom.gate(fixed)
        assert passed.state is AvailabilityState.AVAILABLE
        assert passed.passed is True
        assert hz_sbom.unknown_components(fixed) == ()

    def test_license_only_gap_is_also_a_refusal(self) -> None:
        document = hz_sbom.sbom_for_config(
            minimal_config(packages=(("curl", "8.5.0-2"),), kernel_version="6.1.52-1"),
            license_map={"linux-image-amd64": ("GPL-2.0-only",)},
            generated_at=NOW,
        )
        verdict = hz_sbom.gate(document)
        assert verdict.passed is False
        assert "curl:license" in verdict.offenders
        assert hz_sbom.gate(document, require_complete_licenses=False).passed is True

    def test_observation_comes_from_a_real_control_stream(self) -> None:
        status = (
            "Package: sudo\nVersion: 1.9.15p5-1\nMaintainer: Debian sudo <pkg-sudo@lists.debian.org>\n"
            "Architecture: amd64\nDescription: privileged-earned commands\n\n"
            "Package: broken\nArchitecture: amd64\nDescription: no Version field\n\n"
        )
        components = hz_sbom.dpkg_status_components(status)
        by_name = {c.name: c for c in components}
        assert by_name["sudo"].evidence == hz_sbom.OBSERVED
        assert by_name["sudo"].supplier == "Debian sudo <pkg-sudo@lists.debian.org>"
        # the package whose control record has no Version is NOT_CHECKED, not guessed
        assert by_name["broken"].version == hz_sbom.NOT_CHECKED
        assert by_name["broken"].evidence == hz_sbom.NOT_CHECKED

    def test_observing_a_tree_reads_what_is_actually_there(self, tmp_path: Path) -> None:
        write_file(tmp_path, "var/lib/dpkg/status", "Package: sudo\nVersion: 1.9.15p5-1\nMaintainer: Debian\n\n")
        write_file(tmp_path, "usr/share/doc/sudo/copyright", "Format: MIT License\n")
        write_file(tmp_path, "usr/share/doc/orphan/copyright", "This package ships no license grant.\n")
        components = hz_sbom.observed_components_from_tree(tmp_path)
        by_name = {c.name: c for c in components}
        assert by_name["sudo"].licenses_declared == ("MIT",)
        assert by_name["sudo"].source.startswith("var/lib/dpkg/status")
        # present in doc but with no recognizable grant: still no assertion
        assert by_name["orphan"].licenses_declared == (hz_sbom.LICENSE_NOT_CHECKED,)
        assert by_name["orphan"].evidence == hz_sbom.NOT_CHECKED

    def test_copyright_license_lookup_is_literal_not_fuzzy(self) -> None:
        assert hz_sbom.observed_license_from_copyright("License: Apache-2.0\napache software license\n") == ("Apache-2.0",)
        # "GPL-ish" is not a license statement
        assert hz_sbom.observed_license_from_copyright("License: some permissive-ish terms\n") == ()

    def test_cross_check_names_both_directions_of_drift(self) -> None:
        observed = (
            hz_sbom.Component(name="sudo", version="1.9.15p5-1", evidence=hz_sbom.OBSERVED, licenses_declared=("MIT",)),
            hz_sbom.Component(name="unexpected-package", version="1.0", evidence=hz_sbom.OBSERVED, licenses_declared=("MIT",)),
        )
        document = hz_sbom.sbom_for_config(
            minimal_config(packages=(("sudo", "1.9.15p5-1"),), kernel_version="6.1.52-1"),
            license_map={"sudo": ("MIT",), "linux-image-amd64": ("GPL-2.0-only",)},
            observed=observed,
            generated_at=NOW,
        )
        diff = hz_sbom.cross_check(document)
        assert "unexpected-package" in diff.observed_not_declared
        assert "linux-image-amd64" in diff.declared_not_observed
        assert diff.drifted is True
        # control: a declared set with no observation reports no phantom drift
        quiet = hz_sbom.sbom_for_config(
            minimal_config(packages=(("sudo", "1.9.15p5-1"),), kernel_version="6.1.52-1"),
            license_map={"sudo": ("MIT",), "linux-image-amd64": ("GPL-2.0-only",)},
            generated_at=NOW,
        )
        assert hz_sbom.cross_check(quiet).observed_not_declared == ()

    def test_a_component_cannot_claim_unknown_evidence_with_a_version(self) -> None:
        with pytest.raises(hz_sbom.SbomError, match="contradicts itself"):
            hz_sbom.Component(name="sudo", version="1.9.15p5-1", evidence=hz_sbom.NOT_CHECKED)
        with pytest.raises(hz_sbom.SbomError, match="empty version"):
            hz_sbom.Component(name="sudo", version="")
        with pytest.raises(hz_sbom.SbomError, match="unusable license identifier"):
            hz_sbom.Component(name="sudo", version="1", licenses_declared=("MIT; Apache",))

    def test_duplicate_bom_ref_is_refused(self) -> None:
        one = hz_sbom.Component(name="sudo", version="1.9.15p5-1", licenses_declared=("MIT",))
        with pytest.raises(hz_sbom.SbomError, match="duplicate bom-ref"):
            hz_sbom.SbomDocument(components=(one, one))

    def test_schema_validation_is_declared_not_checked(self) -> None:
        assert hz_sbom.SCHEMA_VALIDATION is AvailabilityState.NOT_CHECKED
        assert "schema" in hz_sbom.SCHEMA_VALIDATION_REASON.lower()
        assert hz_sbom.gate(self.seeded_document()).to_dict()["schema_validation"] == "NOT_CHECKED"

    def test_the_document_can_be_written_and_reread(self, tmp_path: Path) -> None:
        document = self.seeded_document()
        path = document.write(tmp_path / "out" / "herizon.cdx.json")
        blob = json.loads(path.read_text(encoding="utf-8"))
        assert blob["digest"] == document.digest()
        assert len(blob["components"]) == len(document.components)
        assert "sk-proj" not in json.dumps(blob)


# =========================================================================== #
# HZ-048 · secretscan.py — the no-secrets-in-image gate
# =========================================================================== #


class TestSecretScan:
    def test_a_private_key_block_is_a_blocker(self) -> None:
        pem = (
            "-----BEGIN OPENSSH PRIVATE KEY-----\n"
            "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZWQyNTUx\n"
            "-----END OPENSSH PRIVATE KEY-----\n"
        )
        findings = hz_secretscan.scan_text(pem, path="etc/ssh/sshd_config.d/key")
        assert [f.rule_id for f in findings] == ["private-key-block"]
        assert findings[0].severity == hz_secretscan.Severity.BLOCKER
        assert "b3BlbnNzaC1r" not in json.dumps([f.to_dict() for f in findings])

    def test_a_runtime_token_path_is_caught_by_its_name_alone(self, tmp_path: Path) -> None:
        # ``state/gateway.token`` is the shape a live Herizon runtime leaves behind.
        write_file(tmp_path, "state/gateway.token", "not-read-by-name-only\n")
        report = hz_secretscan.scan_tree(tmp_path)
        rules = set(hz_secretscan.findings_by_rule(report))
        assert "runtime-token-path" in rules
        verdict = hz_secretscan.gate(report)
        assert verdict.state is AvailabilityState.DENIED and verdict.passed is False

    def test_a_high_entropy_token_is_caught(self) -> None:
        findings = hz_secretscan.scan_text(f"model_ref={SEEDED_SECRET}\n")
        assert {f.rule_id for f in findings} == {"high-entropy-token"}
        assert findings[0].value_length == len(SEEDED_SECRET)

    def test_a_named_secret_assignment_in_an_env_file_is_caught(self) -> None:
        text = (
            "HZ_DASHBOARD_PORT=8788\n"
            f"OPENAI_API_KEY={SEEDED_OPENAI}\n"
            "GATEWAY_SECRET=\n"
        )
        findings = hz_secretscan.scan_text(text, path="etc/herizon/herizon.env")
        by_line = {f.line: f.rule_id for f in findings}
        assert by_line[2] in ("env-secret-assignment", "provider-token-prefix", "high-entropy-token")
        assert by_line[3] == "empty-secret-assignment"
        assert 1 not in by_line  # a port is not a secret

    def test_a_seeded_secret_in_a_nested_directory_is_found(self, tmp_path: Path) -> None:
        nested = "srv/app/.mesh-backup-20260915/opt/herizon/conf.d/providers.json"
        write_file(tmp_path, "README", "Herizon OS candidate root\n")
        write_file(tmp_path, nested, json.dumps({"line": {"token": SEEDED_OPENAI}}) + "\n")
        report = hz_secretscan.scan_tree(tmp_path)
        assert report.findings
        located = [f for f in report.findings if f.path.endswith("providers.json")]
        assert located, [f.path for f in report.findings]
        assert located[0].location().endswith(":1")
        assert located[0].path == nested
        assert hz_secretscan.gate(report).passed is False

    def test_the_report_never_echoes_a_secret(self, tmp_path: Path) -> None:
        write_file(tmp_path, "state/gateway.token", SEEDED_OPENAI + "\n")
        write_file(tmp_path, "etc/herizon.env", f"LINE_CHANNEL_ACCESS_TOKEN={SEEDED_SECRET}\n")
        write_file(tmp_path, "id_rsa", "-----BEGIN RSA PRIVATE KEY-----\nQUJDREVG\n-----END RSA PRIVATE KEY-----\n")
        report = hz_secretscan.scan_tree(tmp_path)
        assert report.findings
        rendered = json.dumps(report.to_dict(), sort_keys=True) + report.to_json() + report.digest()
        for secret in (SEEDED_OPENAI, SEEDED_SECRET, "QUJDREVG"):
            assert secret not in rendered, secret
        # and every finding still says something useful about the value it hid
        for finding in report.findings:
            assert hz_secretscan.TOKEN_REDACTION in finding.redacted
            assert finding.value_digest.startswith("sha256:")
            assert len(finding.value_digest) == 71
        assert hz_secretscan.gate(report).state is AvailabilityState.DENIED

    def test_digests_in_a_benign_tree_are_not_findings(self, tmp_path: Path) -> None:
        benign = "\n".join(
            [
                "source_hash=sha256:" + BENIGN_SHA256,
                "content_hash " + BENIGN_SHA256,
                "git_object=" + BENIGN_SHA1,
                "commit " + BENIGN_SHA256[:40],
                "md5sum " + hashlib.md5(b"pool").hexdigest(),
                "current_hash: \"" + "0" * 64 + "\"",
                "path=/usr/lib/x86_64-linux-gnu/libssl.so.3",
                "url=https://deb.debian.org/debian/pool/main/l/linux/herizon-core_0.9.0_amd64.deb",
                "HZ_DASHBOARD_PORT=8788",
                "BINARY_FILESYSTEM=squashfs",
                "-----BEGIN CERTIFICATE-----",
                "MIIDdzCCAl+gAwIBAgIUAbCdEfGhIjKlMnOpQrStUvWxYzowDQYJKoZIhvcNAQELBQAw",
                "-----END CERTIFICATE-----",
                "export DEBIAN_FRONTEND=noninteractive",
                "Maintainer: Debian X Strike Force <debian-x@lists.debian.org>",
            ]
        )
        write_file(tmp_path, "var/lib/herizon/receipts.jsonl", benign + "\n")
        report = hz_secretscan.scan_tree(tmp_path)
        assert report.findings == (), [f.to_dict() for f in report.findings]
        verdict = hz_secretscan.gate(report)
        assert verdict.passed is True and verdict.state is AvailabilityState.AVAILABLE
        assert report.suppressed, "the digest rule must show what it held back"
        assert all(s.reason for s in report.suppressed)

    def test_the_digest_suppression_is_two_sided(self) -> None:
        line = "content_hash " + BENIGN_SHA256
        assert hz_secretscan.digest_suppression_reason(BENIGN_SHA256, line) != ""
        assert hz_secretscan.digest_suppression_reason(SEEDED_SECRET, line) == ""
        assert hz_secretscan.digest_suppression_reason("a" * 30, "x") == ""  # not a digest length
        assert hz_secretscan.shannon_entropy_bits_per_char("a" * 64) == 0.0
        assert hz_secretscan.shannon_entropy_bits_per_char(SEEDED_SECRET) > 3.6

    def test_a_certificate_body_is_not_mistaken_for_a_key(self) -> None:
        blob = "-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE" + "Q" * 40 + "\n-----END PUBLIC KEY-----\n"
        assert hz_secretscan.scan_text(blob) == ()

    def test_binary_content_is_not_pretended_to_be_read(self, tmp_path: Path) -> None:
        (tmp_path / "squashfs.bin").write_bytes(b"\x00\x01\x02sqsh" + b"\xff" * 40)
        report = hz_secretscan.scan_tree(tmp_path)
        assert report.coverage_complete is False
        assert [s.reason for s in report.skipped] == ["binary: only the private-key block rule applied"]
        verdict = hz_secretscan.gate(report)
        assert verdict.state is AvailabilityState.NOT_CHECKED
        assert verdict.passed is False
        assert "an unread file is not an absent secret" in verdict.reason

    def test_a_private_key_inside_a_binary_container_is_still_found(self, tmp_path: Path) -> None:
        payload = b"\x00\x01\x02" + (
            "-----BEGIN ENCRYPTED PRIVATE KEY-----\nQUJD\n-----END ENCRYPTED PRIVATE KEY-----\n"
        ).encode("ascii")
        (tmp_path / "blob.bin").write_bytes(payload)
        report = hz_secretscan.scan_tree(tmp_path)
        assert {f.rule_id for f in report.findings} == {"private-key-block"}
        assert hz_secretscan.gate(report).state is AvailabilityState.DENIED

    def test_an_oversized_file_blocks_a_pass(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        write_file(tmp_path, "pool/large.deb", "x" * 4000)
        monkeypatch.setattr(hz_secretscan, "MAX_FILE_BYTES", 1024)
        report = hz_secretscan.scan_tree(tmp_path)
        assert report.files_scanned == 0
        assert hz_secretscan.gate(report).state is AvailabilityState.NOT_CHECKED
        # control: raising the cap makes the same tree fully covered
        monkeypatch.setattr(hz_secretscan, "MAX_FILE_BYTES", 64 * 1024)
        clean = hz_secretscan.scan_tree(tmp_path)
        assert clean.coverage_complete is True and hz_secretscan.gate(clean).passed is True

    def test_a_verdict_cannot_mark_a_non_success_state_as_passed(self) -> None:
        for state in sorted(NON_SUCCESS_STATES):
            with pytest.raises(hz_secretscan.ScanCoverageRefusal):
                hz_secretscan.SecretScanVerdict(
                    state=AvailabilityState(state),
                    passed=True,
                    reason="would be a fabricated pass",
                )

    def test_excluded_directories_are_declared_in_the_report(self, tmp_path: Path) -> None:
        write_file(tmp_path, "node_modules/left-pad/index.js", f"token={SEEDED_OPENAI}\n")
        write_file(tmp_path, "usr/lib/herizon/cli.py", "print('herizon')\n")
        report = hz_secretscan.scan_tree(tmp_path)
        assert "node_modules" in report.excluded_dirs
        assert report.files_scanned == 1
        # the exclusion is visible, so it cannot hide a finding silently
        named = hz_secretscan.scan_tree(tmp_path, exclude_dirs=frozenset())
        assert any("node_modules" in f.path for f in named.findings)

    def test_a_missing_root_is_an_error_not_a_clean_report(self, tmp_path: Path) -> None:
        with pytest.raises(hz_secretscan.SecretScanError):
            hz_secretscan.scan_tree(tmp_path / "not-here")
        with pytest.raises(hz_secretscan.SecretScanError):
            hz_secretscan.scan_tree(write_file(tmp_path, "file.txt", "x\n"))

    def test_the_provider_prefix_rule_needs_a_boundary(self) -> None:
        # ``sk-`` inside ``task-scale`` must not fire, or the gate dies of noise
        assert hz_secretscan.scan_text("task-scale=2 herizon-task-scheduler-enabled-true") == ()
        assert {f.rule_id for f in hz_secretscan.scan_text("key sk-projabcdefghijklmnop1234")} >= {"provider-token-prefix"}

    def test_every_documented_rule_is_reachable(self) -> None:
        assert hz_secretscan.SCAN_RULES >= {
            "private-key-block",
            "runtime-token-path",
            "env-secret-assignment",
            "high-entropy-token",
            "provider-token-prefix",
            "jwt-shaped-value",
        }
        jwt = ".".join(["eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9", "eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZS" "I6IkpvaG4gRG9lIiwiaWF0IjoxNTE2MjM5MDIyfQ", "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"])
        assert "jwt-shaped-value" in {f.rule_id for f in hz_secretscan.scan_text(f"session={jwt}\n")}


# =========================================================================== #
# HZ-048 · identity.py — machine identity generated at install
# =========================================================================== #


class TestMachineIdentity:
    def test_two_installs_on_two_machines_produce_two_identities(self, tmp_path: Path) -> None:
        first = hz_identity.install_identity(tmp_path / "machine-a")
        second = hz_identity.install_identity(tmp_path / "machine-b")
        assert first.machine_id != second.machine_id
        assert first.installation_id != second.installation_id
        assert first.identity_seed_digest != second.identity_seed_digest
        assert first.entropy_bits == hz_identity.ENTROPY_BITS

    def test_the_generator_draws_from_the_os_csprng_not_a_constant(self) -> None:
        seen = {hz_identity.generate_machine_identity().machine_id for _ in range(8)}
        assert len(seen) == 8
        sample = hz_identity.generate_machine_identity()
        assert "secrets.token_hex" in sample.entropy_source
        assert "NOT_CHECKED" not in sample.entropy_source
        # and no default in the module repeats a value
        assert hz_identity.template_for_image().created_at == "NOT_CHECKED"

    def test_the_shipped_template_carries_no_identity_value(self) -> None:
        template = hz_identity.template_for_image()
        template.assert_carries_no_identity()
        text = template.shipped_text()
        for field in hz_identity.IDENTITY_BEARING_FIELDS:
            assert hz_identity.placeholder_for(field) in text
        assert template_for_image_values(text) == set()

    def test_a_template_holding_a_real_value_is_refused_at_construction(self) -> None:
        real = hz_identity.generate_machine_identity()
        with pytest.raises(hz_identity.IdentityError, match="baked identity"):
            hz_identity.IdentityTemplate(fields={**{f: hz_identity.placeholder_for(f) for f in hz_identity.IDENTITY_BEARING_FIELDS}, "machine_id": real.machine_id})
        with pytest.raises(hz_identity.IdentityError, match="exactly"):
            hz_identity.IdentityTemplate(fields={"machine_id": hz_identity.placeholder_for("machine_id")})

    def test_the_emitted_image_config_contains_no_identity_value(self) -> None:
        config = hz_config.herizon_developer_candidate()
        produced = {
            "machine_id": hz_identity.generate_machine_identity(),
            "second": hz_identity.generate_machine_identity(),
        }
        values = {
            value
            for identity in produced.values()
            for value in (identity.machine_id, identity.installation_id, identity.instance_nonce, identity.identity_seed_digest)
        }
        for relative, text in config.to_config_tree().items():
            assert hz_identity.rendered_template_is_identity_free(text, dict.fromkeys(values)), relative
        # and the config does carry the *template*, so the claim is not vacuous
        joined = "\n".join(config.to_config_tree().values())
        assert "identity" in joined.lower()

    def test_install_writes_under_the_given_root_and_reads_back(self, tmp_path: Path) -> None:
        installed = hz_identity.install_identity(tmp_path / "root")
        path = tmp_path / "root" / Path(*hz_identity.IDENTITY_PATH.split("/"))
        assert path.is_file()
        loaded = hz_identity.load_installed_identity(tmp_path / "root")
        assert loaded.digest() == installed.digest()
        assert (tmp_path / "root" / "usr" / "share" / "herizon" / "identity.template.json").is_file()

    def test_an_installed_identity_does_not_trip_the_image_secret_gate(self, tmp_path: Path) -> None:
        """The two HZ-048 clauses have to coexist: install an identity, ship no secrets.

        If the gate flagged ``etc/herizon/identity.json`` the installer would have to be
        switched off to pass it, which is how secret gates die.  The values are CSPRNG
        hex and a canonical ``sha256:`` digest, and the filename is not a token/keystore
        shape, so the scan is clean — while the same tree with a leaked token still fails.
        """
        root = tmp_path / "installed"
        identity = hz_identity.install_identity(root)
        clean = hz_secretscan.scan_tree(root)
        assert clean.findings == (), [f.to_dict() for f in clean.findings]
        assert hz_secretscan.gate(clean).passed is True
        assert clean.coverage_complete is True
        # control: the same root, one connector token written by a careless provider setup
        write_file(root, "state/gateway.token", SEEDED_OPENAI + "\n")
        dirty = hz_secretscan.scan_tree(root)
        assert hz_secretscan.gate(dirty).state is AvailabilityState.DENIED
        rendered = json.dumps(dirty.to_dict())
        assert SEEDED_OPENAI not in rendered
        assert identity.machine_id not in rendered

    def test_a_second_install_does_not_rotate_the_machines_identity(self, tmp_path: Path) -> None:
        first = hz_identity.install_identity(tmp_path / "root")
        again = hz_identity.install_identity(tmp_path / "root")
        assert again.machine_id == first.machine_id
        assert hz_identity.read_installed_identity(tmp_path / "root").machine_id == first.machine_id

    def test_reading_a_root_that_was_never_installed_refuses(self, tmp_path: Path) -> None:
        with pytest.raises(hz_identity.IdentityRefusal, match="no installed identity"):
            hz_identity.read_installed_identity(tmp_path)

    def test_a_corrupt_or_short_identity_cannot_be_loaded(self, tmp_path: Path) -> None:
        hz_identity.install_identity(tmp_path / "root")
        path = tmp_path / "root" / Path(*hz_identity.IDENTITY_PATH.split("/"))
        blob = json.loads(path.read_text(encoding="utf-8"))
        blob["machine_id"] = "herizon-golden-0000000000000000"
        path.write_text(json.dumps(blob), encoding="utf-8")
        with pytest.raises(hz_identity.IdentityError, match="unusable shape"):
            hz_identity.read_installed_identity(tmp_path / "root")

    def test_platform_facts_seed_the_identity_but_never_are_the_identity(self) -> None:
        seed = hz_identity.derive_installer_seed("4c4c4544-0032-4d10-8032-b6c04f534a51", "S7ZNNYSDA91234")
        assert seed.startswith("sha256:")
        assert seed == hz_identity.derive_installer_seed(
            "4c4c4544-0032-4d10-8032-b6c04f534a51", "S7ZNNYSDA91234"
        )
        assert seed != hz_identity.derive_installer_seed(
            "4c4c4544-0032-4d10-8032-b6c04f534a51", "S7ZNNYSDA99999"
        )
        assert hz_identity.derive_installer_seed() == hz_identity.derive_installer_seed("")
        assert hz_identity.derive_installer_seed("a", "b") != hz_identity.derive_installer_seed("b", "a")
        # the seed is mixed in, not used as the identifier: a 32-hex platform UUID would
        # be a copyable identity across a cloned golden image
        identity = hz_identity.generate_machine_identity(installer_seed=seed)
        assert identity.machine_id != seed.split(":", 1)[1][:32]
        assert len({identity.machine_id, identity.installation_id, identity.instance_nonce}) == 3

    def test_a_deterministic_provider_is_labelled_as_one(self) -> None:
        provider = hz_identity.make_entropy_provider("ab" * 32, label="unit-test-fixture")
        identity = hz_identity.generate_machine_identity(entropy=provider, installer_seed="smbios-test")
        assert "test-only-provider" in identity.entropy_source
        assert identity.machine_id == hz_identity.generate_machine_identity(
            entropy=hz_identity.make_entropy_provider("ab" * 32, label="unit-test-fixture"),
            installer_seed="smbios-test",
        ).machine_id
        # the same seed under a different label is a different identity: the label is load-bearing
        assert identity.machine_id != hz_identity.generate_machine_identity(
            entropy=hz_identity.make_entropy_provider("ab" * 32, label="other-fixture"),
            installer_seed="smbios-test",
        ).machine_id
        with pytest.raises(hz_identity.IdentityError, match="deterministic"):
            hz_identity.make_entropy_provider("ab" * 32, label="  ")
        with pytest.raises(hz_identity.IdentityError):
            hz_identity.make_entropy_provider("tooshort", label="unit-test")

    def test_a_provider_that_repeats_itself_is_refused(self) -> None:
        constant = lambda nbytes: "cd" * nbytes  # noqa: E731 - the point is a broken provider
        with pytest.raises(hz_identity.IdentityError, match="repeated itself"):
            hz_identity.generate_machine_identity(entropy=constant)
        with pytest.raises(hz_identity.IdentityError, match="unusable draw"):
            hz_identity.generate_machine_identity(entropy=lambda n: "not-hex")

    def test_render_fills_the_template_and_stops_calling_itself_a_template(self) -> None:
        template = hz_identity.template_for_image()
        identity = hz_identity.generate_machine_identity()
        rendered_text = template.render(identity)
        rendered = json.loads(rendered_text)
        assert rendered["fields"]["machine_id"] == identity.machine_id
        assert rendered["kind"] == hz_identity.INSTALLED_KIND
        assert rendered["created_at"] == identity.generated_at
        assert "{{" not in rendered_text
        # the shipped artifact is unchanged by rendering it
        assert template.shipped_text() != rendered_text
        template.assert_carries_no_identity()
        # the public projection keeps no seed material
        assert "identity_seed_digest" not in identity.public_projection()

    def test_install_time_claims_stay_not_checked(self) -> None:
        rows = hz_identity.certification().to_dict()["rows"]
        assert rows["template_carries_no_identity"] == "AVAILABLE"
        assert rows["distinct_per_install"] == "AVAILABLE"
        for name in ("installer_ran_the_generator", "csprng_seeded_at_first_boot", "golden_image_clone_divergence"):
            assert rows[name] == "NOT_CHECKED", name
            assert name in hz_identity.UNPROVEN_ROWS


def template_for_image_values(text: str) -> set[str]:
    """Any 32-hex identifier in the template text would be a baked identity."""
    import re

    return set(re.findall(r"\b[0-9a-f]{32}\b", text))


# =========================================================================== #
# HZ-051 · signing.py — the envelope, and what it honestly is
# =========================================================================== #


class TestSigning:
    def test_the_implemented_scheme_is_named_in_the_artifact(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        envelope = hz_signing.sign_manifest({"component": "herizon-core", "version": "0.9.0"}, key)
        blob = envelope.to_dict()
        assert blob["scheme"] == hz_signing.HMAC_SHA256 == "hmac-sha256"
        assert blob["asymmetric"] is False
        assert key.secret_preview_is_absent() is True

    def test_ed25519_is_named_and_not_checked(self, tmp_path: Path) -> None:
        assert "ed25519" in hz_signing.ASYMMETRIC_SCHEMES
        assert hz_signing.ASYMMETRIC_VERDICT is AvailabilityState.NOT_CHECKED
        assert hz_signing.ASYMMETRIC_VERDICT.value == "NOT_CHECKED"
        verdict = hz_signing.asymmetric_verdict()
        assert verdict["state"] == "NOT_CHECKED"
        assert verdict["implemented_scheme"] == "hmac-sha256"
        assert "ed25519" in verdict["unimplemented_schemes"]
        assert "NOT_CHECKED" in hz_signing.SCHEME_REGISTRY["ed25519"]
        # an unimplemented scheme cannot be registered as a trusted one
        with pytest.raises(hz_signing.SigningError, match="NOT_CHECKED"):
            hz_signing.VerificationPolicy(trusted_scheme="ed25519")
        # nor can an ed25519 key or envelope be manufactured by pretending
        with pytest.raises(hz_signing.SigningError, match="cannot produce or verify"):
            hz_signing.SigningKey(key_id="hz-fake-ed25519", _secret=b"0" * 32, scheme="ed25519")
        with pytest.raises(hz_signing.SigningError, match="no such signature"):
            hz_signing.SignedManifest(
                payload={"a": 1}, payload_digest=canonical_digest({"a": 1}), scheme="ed25519",
                key_id="hz-image-2026a", protected={}, signature="ZmFrZQ", signed_at=PAST,
            )
        # and an envelope *offered* as ed25519 is answered NOT_CHECKED, never passed
        offered = {
            "payload": {"a": 1}, "payload_digest": canonical_digest({"a": 1}), "scheme": "ed25519",
            "key_id": "hz-image-2026a", "protected": {}, "signature": "ZmFrZQ", "signed_at": PAST,
        }
        result = hz_signing.verify_manifest(offered, keys=[make_key(tmp_path, "hz-image-2026a")], policy=policy())
        assert result.state is AvailabilityState.NOT_CHECKED and result.passed is False
        assert result.code == "SCHEME_NOT_CHECKED"

    def test_an_unheard_of_scheme_is_denied_not_checked(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        envelope = hz_signing.sign_manifest({"a": 1}, key)
        forged = json.loads(json.dumps(envelope.to_dict()))
        forged["scheme"] = "ed448-very-trustworthy"
        verdict = hz_signing.verify_manifest(forged, keys=[key], policy=policy())
        assert verdict.state is AvailabilityState.DENIED
        assert verdict.code == "SCHEME_UNSUPPORTED"
        assert verdict.passed is False

    def test_a_requirement_for_asymmetric_cannot_be_satisfied_by_hmac(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        envelope = hz_signing.sign_manifest({"a": 1}, key)
        strict = policy(require_asymmetric=True)
        verdict = hz_signing.verify_manifest(envelope, keys=[key], policy=strict)
        assert verdict.state is AvailabilityState.NOT_CHECKED
        assert verdict.passed is False
        assert verdict.code == "ASYMMETRIC_NOT_CHECKED"
        # control: without that requirement the same envelope verifies
        assert hz_signing.verify_manifest(envelope, keys=[key], policy=policy()).passed is True

    def test_the_signature_covers_the_canonical_manifest_digest(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        payload = {"b": 2, "a": 1}
        envelope = hz_signing.sign_manifest(payload, key)
        assert envelope.payload_digest == canonical_digest({"a": 1, "b": 2})
        assert envelope.payload_digest == hz_signing.manifest_digest(payload)
        assert hz_signing.verify_manifest(envelope, keys=[key], policy=policy()).passed is True

    def test_a_changed_payload_is_refused(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        envelope = hz_signing.sign_manifest({"version": "0.9.0"}, key)
        tampered = json.loads(json.dumps(envelope.to_dict()))
        tampered["payload"]["version"] = "1.0.0"
        verdict = hz_signing.verify_manifest(tampered, keys=[key], policy=policy())
        assert verdict.passed is False
        assert verdict.code == "PAYLOAD_DIGEST_MISMATCH"
        # control: the untouched envelope from the same key still verifies
        assert hz_signing.verify_manifest(envelope, keys=[key], policy=policy()).passed is True

    def test_moving_the_expiry_window_breaks_the_signature(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        envelope = hz_signing.sign_manifest({"a": 1}, key, not_before=PAST, not_after=FUTURE)
        stretched = json.loads(json.dumps(envelope.to_dict()))
        stretched["protected"]["not_after"] = "2038-01-01T00:00:00+00:00"
        verdict = hz_signing.verify_manifest(stretched, keys=[key], policy=policy())
        assert verdict.passed is False and verdict.code == "SIGNATURE_INVALID"
        assert hz_signing.verify_manifest(envelope, keys=[key], policy=policy()).passed is True

    def test_an_envelope_past_its_own_window_is_refused(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        envelope = hz_signing.sign_manifest({"a": 1}, key, not_after="2026-09-02T00:00:00+00:00")
        verdict = hz_signing.verify_manifest(envelope, keys=[key], policy=policy(NOW))
        assert verdict.state is AvailabilityState.DENIED and verdict.code == "ENVELOPE_EXPIRED"
        # control: before the window closes the same envelope is fine
        assert hz_signing.verify_manifest(envelope, keys=[key], policy=policy(PAST)).passed is True

    def test_a_signature_from_another_key_is_refused(self, tmp_path: Path) -> None:
        signer = make_key(tmp_path, "hz-image-2026a")
        other = make_key(tmp_path, "hz-image-2026b")
        envelope = hz_signing.sign_manifest({"a": 1}, signer)
        verdict = hz_signing.verify_manifest(envelope, keys=[other], policy=policy())
        assert verdict.passed is False and verdict.code == "KEY_ABSENT"
        assert hz_signing.verify_manifest(envelope, keys=[signer], policy=policy()).passed is True

    def test_an_untrusted_key_is_refused_by_the_ring(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-rogue-2026z")
        envelope = hz_signing.sign_manifest({"a": 1}, key)
        verdict = hz_signing.verify_manifest(envelope, keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy())
        assert verdict.state is AvailabilityState.DENIED and verdict.code == "KEY_UNTRUSTED"
        assert hz_signing.verify_manifest(envelope, keys=[key], ring=valid_ring("hz-rogue-2026z"), policy=policy()).passed is True

    def test_a_revoked_key_is_refused_before_any_mac_comparison(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        envelope = hz_signing.sign_manifest({"a": 1}, key)
        ring = valid_ring("hz-image-2026a").with_record(
            hz_signing.KeyRecord(key_id="hz-image-2026a", revoked=True, revoked_reason="extracted in a drill")
        )
        verdict = hz_signing.verify_manifest(envelope, keys=[key], ring=ring, policy=policy())
        assert verdict.state is AvailabilityState.DENIED and verdict.code == "KEY_REVOKED"
        # control: the same key, un-revoked, verifies
        assert hz_signing.verify_manifest(envelope, keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy()).passed is True

    def test_an_expired_trust_record_is_refused(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        envelope = hz_signing.sign_manifest({"a": 1}, key)
        ring = hz_signing.KeyRing(
            records={"hz-image-2026a": hz_signing.KeyRecord(key_id="hz-image-2026a", not_after="2026-09-01T00:00:00+00:00")}
        )
        verdict = hz_signing.verify_manifest(envelope, keys=[key], ring=ring, policy=policy(NOW))
        assert verdict.state is AvailabilityState.DENIED and verdict.code == "KEY_EXPIRED"
        # control: one day earlier the same record is inside its window
        assert hz_signing.verify_manifest(envelope, keys=[key], ring=ring, policy=policy("2026-08-31T00:00:00+00:00")).passed is True

    def test_a_revocation_must_state_its_reason(self) -> None:
        with pytest.raises(hz_signing.SigningError, match="must state why"):
            hz_signing.KeyRecord(key_id="k-0001", revoked=True, revoked_reason="   ")

    def test_key_rotation_keeps_old_signatures_verifiable_only_while_trusted(self, tmp_path: Path) -> None:
        old = make_key(tmp_path, "hz-image-2025y")
        new = make_key(tmp_path, "hz-image-2026a")
        old_envelope = hz_signing.sign_manifest({"a": 1}, old)
        ring = valid_ring("hz-image-2025y", "hz-image-2026a")
        assert hz_signing.verify_manifest(old_envelope, keys=[old, new], ring=ring, policy=policy()).passed is True
        retired = ring.with_record(
            hz_signing.KeyRecord(key_id="hz-image-2025y", not_after=FUTURE, revoked=True, revoked_reason="rotated 2026-01")
        )
        assert hz_signing.verify_manifest(old_envelope, keys=[old, new], ring=retired, policy=policy()).code == "KEY_REVOKED"

    def test_a_key_ring_export_carries_no_secret(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        rendered = json.dumps(valid_ring("hz-image-2026a").to_dict(), sort_keys=True)
        assert key._secret.hex() not in rendered
        assert "secret" not in rendered
        assert rendered.count("hmac-sha256") == 1

    def test_key_material_is_never_written_into_the_repository_or_operator_roots(self, tmp_path: Path) -> None:
        with pytest.raises(hz_signing.KeyMaterialRefusal, match="inside the repository"):
            hz_signing.generate_signing_key(REPO_ROOT / "build" / "keys", "hz-repo-key")
        for forbidden in ("state", "workspaces", "logs", "results"):
            with pytest.raises(hz_signing.KeyMaterialRefusal, match="durable operator root"):
                hz_signing.generate_signing_key(tmp_path / forbidden, "hz-operator-key")
        # control: a disposable directory is fine and produces the key file
        key, path = hz_signing.generate_signing_key(tmp_path / "disposable", "hz-image-2026a")
        assert path.is_file() and key.key_id == "hz-image-2026a"
        assert not (REPO_ROOT / "build" / "keys").exists(), "a refused key write must leave nothing behind"
        if os.name == "posix":
            # 0600 is only enforceable where POSIX modes mean anything.  A Windows drive
            # mounted under WSL/drvfs accepts chmod and ignores it, so the test first asks
            # the filesystem whether chmod had any effect at all before demanding the mode;
            # on this workstation (NTFS) the honest result is "not assertable".
            control = tmp_path / "mode-control.txt"
            control.write_text("x", encoding="utf-8")
            honored = (path.stat().st_mode & 0o777) != (control.stat().st_mode & 0o777)
            if honored:
                assert path.stat().st_mode & 0o777 == 0o600

    def test_the_revocation_list_and_the_expired_set_are_queryable_data(self) -> None:
        ring = valid_ring("hz-image-2025y", "hz-image-2026a", "hz-image-2026b", not_after="2026-10-01T00:00:00+00:00")
        assert ring.revoked_key_ids() == ()
        assert ring.expired_key_ids(NOW) == ()  # 2026-10-01 is after 2026-09-24
        rotated = ring.with_record(
            hz_signing.KeyRecord(key_id="hz-image-2025y", not_after=FUTURE, revoked=True, revoked_reason="retired")
        )
        assert rotated.revoked_key_ids() == ("hz-image-2025y",)
        # a revoked key is not also reported as expired: the two answers stay distinct
        assert "hz-image-2025y" not in rotated.expired_key_ids(NOW)
        assert rotated.expired_key_ids("2026-11-01T00:00:00+00:00") == (
            "hz-image-2026a",
            "hz-image-2026b",
        )
        assert rotated.without("hz-image-2026b").record("hz-image-2026b") is None

    def test_a_weak_or_malformed_key_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(hz_signing.SigningError, match="32 bytes"):
            hz_signing.SigningKey(key_id="hz-weak-0001", _secret=b"short")
        with pytest.raises(hz_signing.SigningError, match="invalid key id"):
            hz_signing.generate_signing_key(tmp_path, "")

    def test_a_loaded_key_round_trips_and_rejects_a_forged_scheme(self, tmp_path: Path) -> None:
        key, path = hz_signing.generate_signing_key(tmp_path, "hz-image-2026a")
        loaded = hz_signing.load_signing_key(path)
        envelope = hz_signing.sign_manifest({"a": 1}, key)
        assert hz_signing.verify_manifest(envelope, keys=[loaded], policy=policy()).passed is True
        blob = json.loads(path.read_text(encoding="utf-8"))
        blob["scheme"] = "ed25519"
        path.write_text(json.dumps(blob), encoding="utf-8")
        with pytest.raises(hz_signing.SigningError, match="only 'hmac-sha256'"):
            hz_signing.load_signing_key(path)

    def test_an_empty_signature_cannot_be_constructed(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        envelope = hz_signing.sign_manifest({"a": 1}, key)
        blob = envelope.to_dict()
        blob["signature"] = ""
        with pytest.raises(hz_signing.SigningError, match="empty signature"):
            hz_signing.SignedManifest.from_dict(blob)

    def test_symmetry_is_declared_where_it_bites(self, tmp_path: Path) -> None:
        assert hz_signing.is_symmetric_scheme(hz_signing.HMAC_SHA256) is True
        assert hz_signing.is_symmetric_scheme("ed25519") is False
        # the consequence, as a test: the holder of a verification key can sign
        key = make_key(tmp_path, "hz-image-2026a")
        ring = valid_ring("hz-image-2026a")
        forged = hz_signing.sign_manifest({"version": "9.9.9"}, key)
        assert hz_signing.verify_manifest(forged, keys=[key], ring=ring, policy=policy()).passed is True
        # which is exactly why a fielded channel must demand the asymmetric answer
        assert hz_signing.verify_manifest(forged, keys=[key], ring=ring, policy=policy(require_asymmetric=True)).passed is False

    def test_the_external_release_key_directory_is_never_read(self, monkeypatch: pytest.MonkeyPatch) -> None:
        opened: list[str] = []

        def _trap(*args: object, **kwargs: object) -> Any:
            opened.append(str(args[0] if args else kwargs))
            raise AssertionError("release signing key material must not be opened by this lane")

        import builtins
        import io

        monkeypatch.setattr(builtins, "open", _trap)
        monkeypatch.setattr(io, "open", _trap)
        monkeypatch.setattr(hz_signing.os, "open", _trap)
        monkeypatch.setattr(hz_signing.os, "scandir", _trap)
        monkeypatch.setattr(hz_signing.os, "listdir", _trap)
        monkeypatch.setattr(Path, "read_bytes", _trap)
        monkeypatch.setattr(Path, "read_text", _trap)
        monkeypatch.setattr(Path, "iterdir", _trap)
        monkeypatch.setattr(Path, "glob", _trap)
        present = hz_signing.external_release_key_material_present()
        assert isinstance(present, bool)
        assert opened == []
        # and the path it records is the one the brief ruled out of scope
        assert hz_signing.EXTERNAL_RELEASE_KEY_MATERIAL.endswith("release-signing-secrets")

    def test_the_whole_lane_runs_with_sockets_blocked(self, tmp_path: Path, no_network: bool) -> None:
        assert no_network is True
        data = _data(tmp_path)
        key = make_key(tmp_path, "hz-image-2026a")
        ring = valid_ring("hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer", user_data=user_state(data, 1))
        assert chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest, known_good=True), key),
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1),
        ).applied
        assert hz_secretscan.scan_tree(data).findings == ()
        document = hz_sbom.sbom_for_config(hz_config.herizon_developer_candidate(), generated_at=NOW)
        assert document.components
        assert hz_identity.generate_machine_identity().machine_id
        assert hz_signing.verify_manifest(
            sign(manifest(version=3, predecessor=chain.head_digest), key), keys=[key], ring=ring, policy=policy()
        ).passed is True


# =========================================================================== #
# HZ-051 · chain.py — lineage, expiry, revocation, migration compat, rollback
# =========================================================================== #


class TestUpdateChain:
    def test_a_valid_signed_update_advances_the_head(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer")
        base = chain.head_digest
        step = sign(manifest(version=2, predecessor=base, known_good=True), key)
        observation = chain.apply_update(step, keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy())
        assert observation.code == "APPLIED" and observation.applied is True
        assert chain.head_version == 2
        assert chain.head_digest == observation.detail["manifest_digest"]
        assert [m.version for m in chain.lineage()] == [1, 2]

    def test_an_update_naming_a_parent_that_is_not_the_head_is_refused(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer")
        fork = sign(manifest(version=2, predecessor="sha256:" + "f" * 64), key)
        observation = chain.apply_update(fork, keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy())
        assert observation.code == hz_chain.PARENT_NOT_HEAD
        assert observation.applied is False and chain.head_version == 1
        # control: the identical manifest with the real head as parent applies
        good = sign(manifest(version=2, predecessor=chain.head_digest), key)
        assert chain.apply_update(good, keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy()).applied is True

    def test_a_replayed_old_manifest_is_refused(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer")
        ring = valid_ring("hz-image-2026a")
        v2 = sign(manifest(version=2, predecessor=chain.head_digest), key)
        assert chain.apply_update(v2, keys=[key], ring=ring, policy=policy()).applied is True
        # the *same still-validly-signed* envelope offered again
        assert chain.apply_update(v2, keys=[key], ring=ring, policy=policy()).code == hz_chain.PARENT_NOT_HEAD
        stale = sign(manifest(version=2, predecessor=chain.head_digest, name="herizon-0-2-copy"), key)
        assert chain.apply_update(stale, keys=[key], ring=ring, policy=policy()).code == hz_chain.VERSION_NOT_MONOTONIC
        # control: bumping the version and linking to the new head applies
        ahead = sign(manifest(version=3, predecessor=chain.head_digest), key)
        assert chain.apply_update(ahead, keys=[key], ring=ring, policy=policy()).applied is True

    def test_an_unsigned_or_forged_envelope_never_reaches_the_lineage_rules(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        other = make_key(tmp_path, "hz-image-2026b")
        chain = hz_chain.UpdateChain(channel="developer")
        forged = json.loads(json.dumps(sign(manifest(version=2, predecessor=chain.head_digest), key).to_dict()))
        forged["payload"]["version"] = 77  # tamper with content the signature covers
        observation = chain.apply_update(forged, keys=[key, other], ring=valid_ring("hz-image-2026a"), policy=policy())
        assert observation.code == hz_chain.SIGNATURE_INVALID
        assert observation.detail["verification_code"] == "PAYLOAD_DIGEST_MISMATCH"
        assert chain.head_version == 1
        # a manifest from a key the ring does not trust is refused before lineage too
        outsider = sign(manifest(version=2, predecessor=chain.head_digest), other)
        refused = chain.apply_update(outsider, keys=[key, other], ring=valid_ring("hz-image-2026a"), policy=policy())
        assert refused.code == hz_chain.SIGNATURE_INVALID
        assert refused.detail["verification_code"] == "KEY_UNTRUSTED"
        # control: the same candidate from the trusted key applies
        assert chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest), key),
            keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy(),
        ).applied is True

    def test_an_expired_manifest_is_refused_until_the_clock_moves(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer")
        ring = valid_ring("hz-image-2026a")
        expiring = sign(manifest(version=2, predecessor=chain.head_digest, expires_at="2026-09-10T00:00:00+00:00"), key)
        observation = chain.apply_update(expiring, keys=[key], ring=ring, policy=policy(NOW))
        assert observation.code == hz_chain.MANIFEST_EXPIRED
        # control: the same manifest inside its window applies
        assert chain.apply_update(expiring, keys=[key], ring=ring, policy=policy(PAST)).applied is True

    def test_a_revoked_key_stops_an_in_flight_update(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer")
        pending = sign(manifest(version=2, predecessor=chain.head_digest), key)
        ring = valid_ring("hz-image-2026a").with_record(
            hz_signing.KeyRecord(key_id="hz-image-2026a", not_after=FUTURE, revoked=True, revoked_reason="fleet exposure")
        )
        observation = chain.apply_update(pending, keys=[key], ring=ring, policy=policy())
        assert observation.code == hz_chain.KEY_REVOKED
        assert chain.known_good() is not None  # the device still has a fallback

    def test_a_manifest_for_another_channel_is_refused(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer")
        candidate = sign(manifest(version=2, predecessor=chain.head_digest, channel="stable"), key)
        observation = chain.apply_update(candidate, keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy())
        assert observation.code == hz_chain.CHANNEL_MISMATCH
        # control
        same = sign(manifest(version=2, predecessor=chain.head_digest, channel="developer"), key)
        assert chain.apply_update(same, keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy()).applied is True

    def test_a_data_migration_that_skips_a_required_schema_version_is_refused(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer")
        ring = valid_ring("hz-image-2026a")
        jump = sign(manifest(version=2, predecessor=chain.head_digest, schema_version=3), key)
        observation = chain.apply_update(jump, keys=[key], ring=ring, policy=policy())
        assert observation.code == hz_chain.SCHEMA_STEP_MISSING
        assert list(observation.detail["missing_steps"]) == [1, 2]
        assert chain.head_version == 1
        # control: declaring both single-version steps makes the same target admissible
        steps = (
            hz_chain.MigrationStep(source=1, label="work-store-1to2", reversible=True, verified="tested"),
            hz_chain.MigrationStep(source=2, label="work-store-2to3", reversible=True, verified="tested"),
        )
        walked = sign(manifest(version=2, predecessor=chain.head_digest, schema_version=3, steps=steps), key)
        applied = chain.apply_update(
            walked, keys=[key], ring=ring, policy=policy(), user_data=user_state(_data(tmp_path), schema_version=3)
        )
        assert applied.code == "APPLIED", applied.reason
        assert applied.detail["migration_steps"] == ["work-store-1to2", "work-store-2to3"]

    def test_a_half_declared_migration_route_is_still_a_gap(self) -> None:
        steps = (hz_chain.MigrationStep(source=1, label="only-one", verified="tested"),)
        assert hz_chain.migration_route(steps, 1, 3) == ()
        assert hz_chain.missing_schema_steps(steps, 1, 3) == (2,)
        # control: a complete route resolves
        full = steps + (hz_chain.MigrationStep(source=2, label="two-three", verified="tested"),)
        assert [s.name for s in hz_chain.migration_route(full, 1, 3)] == ["only-one", "two-three"]
        assert hz_chain.migration_route(full, 2, 2) == ()  # no move, no steps needed

    def test_a_migration_step_cannot_jump_or_state_an_unknown_verification(self) -> None:
        step = hz_chain.MigrationStep(source=1, label="work-store-1to2", verified="tested")
        assert step.target == 2  # a step advances exactly one version; jumping is unrepresentable
        with pytest.raises(hz_chain.ChainViolation):
            hz_chain.MigrationStep(source=0)
        with pytest.raises(hz_chain.ChainViolation):
            hz_chain.MigrationStep(source=1, label="bad label!")
        with pytest.raises(hz_chain.ChainViolation):
            hz_chain.MigrationStep(source=1, label="ok", verified="probably-fine")
        with pytest.raises(hz_chain.ChainViolation, match="same schema version"):
            hz_chain.UpdateManifest(
                version=2, name="herizon-0-2", predecessor_digest=hz_chain.GENESIS_DIGEST,
                artifact_digest="sha256:" + "a" * 64, schema_version=3,
                migrations=(
                    hz_chain.MigrationStep(source=1, label="a"),
                    hz_chain.MigrationStep(source=1, label="b"),
                ),
            )

    def test_an_update_moving_the_schema_backwards_is_sent_to_the_rollback_path(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        data = _data(tmp_path)
        steps = (hz_chain.MigrationStep(source=1, label="s1", reversible=True, verified="tested"),)
        chain = hz_chain.UpdateChain(channel="developer", user_data=user_state(data, schema_version=1))
        ring = valid_ring("hz-image-2026a")
        assert chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest, schema_version=2, steps=steps), key),
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, schema_version=2),
        ).applied is True
        backwards = sign(manifest(version=3, predecessor=chain.head_digest, schema_version=1), key)
        observation = chain.apply_update(
            backwards, keys=[key], ring=ring, policy=policy(), user_data=user_state(data, schema_version=2)
        )
        assert observation.code == hz_chain.SCHEMA_MOVE_BACKWARD

    def test_user_data_ahead_of_the_candidate_is_refused(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        data = _data(tmp_path)
        ring = valid_ring("hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer", user_data=user_state(data, 2))
        observation = chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest, schema_version=1), key),
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 2),
        )
        assert observation.code == hz_chain.USER_DATA_SCHEMA_AHEAD
        assert observation.applied is False and chain.head_version == 1
        # control: the same candidate offering the schema the data already has applies
        steps = (hz_chain.MigrationStep(source=1, label="work-store-1to2", reversible=True, verified="tested"),)
        assert chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest, schema_version=2, steps=steps), key),
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 2),
        ).applied is True

    def test_rollback_returns_to_known_good_and_leaves_user_data_alone(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        data = _data(tmp_path)
        ring = valid_ring("hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer", user_data=user_state(data, 1))
        base = chain.head_digest
        known_good = sign(manifest(version=2, predecessor=base, known_good=True), key)
        assert chain.apply_update(known_good, keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1)).applied
        bad = sign(manifest(version=3, predecessor=chain.head_digest), key)
        assert chain.apply_update(bad, keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1)).applied
        assert chain.head_version == 3

        before = hz_chain.digest_tree(data)
        observation = chain.rollback_to_known_good(keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1))
        assert observation.code == "ROLLED_BACK" and observation.applied is True
        assert chain.head_version == 2
        assert observation.detail["user_data_written_by_rollback"] is False
        # the untouched-newer-state assertion: the data the newer update had produced is
        # still byte-identical, and the newer manifest is still in the ledger, marked back
        assert hz_chain.digest_tree(data) == before
        assert observation.detail["user_data_digest"] == before
        assert [e.manifest.version for e in chain.entries if e.rolled_back] == [3]
        # control: the rolled-back version can be re-offered with the current head as parent
        again = sign(manifest(version=4, predecessor=chain.head_digest, name="herizon-0-4-retry"), key)
        assert chain.apply_update(again, keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1)).applied

    def test_rollback_refuses_to_cross_a_migration_declared_irreversible(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        data = _data(tmp_path)
        ring = valid_ring("hz-image-2026a")
        irreversible = (hz_chain.MigrationStep(source=1, label="work-store-1to2", reversible=False, verified="tested"),)
        chain = hz_chain.UpdateChain(channel="developer", user_data=user_state(data, 1))
        assert chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest, known_good=True), key),
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1),
        ).applied
        assert chain.apply_update(
            sign(manifest(version=3, predecessor=chain.head_digest, schema_version=2, steps=irreversible), key),
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 2),
        ).applied
        before = hz_chain.digest_tree(data)
        observation = chain.rollback_to_known_good(keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 2))
        assert observation.code == hz_chain.ROLLBACK_IRREVERSIBLE_MIGRATION
        assert observation.detail["blocking_steps"] == ["work-store-1to2"]
        assert chain.head_version == 3, "a refused rollback must not move the head"
        assert hz_chain.digest_tree(data) == before, "a refused rollback must not touch the data"

        # control: the identical chain with the step declared reversible rolls back, and
        # the user data the newer update produced is still byte-for-byte what it was.
        reversible = (hz_chain.MigrationStep(source=1, label="work-store-1to2", reversible=True, verified="tested"),)
        twin = hz_chain.UpdateChain(channel="developer", user_data=user_state(data, 1))
        twin.apply_update(
            sign(manifest(version=2, predecessor=twin.head_digest, known_good=True), key),
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1),
        )
        twin.apply_update(
            sign(manifest(version=3, predecessor=twin.head_digest, schema_version=2, steps=reversible), key),
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 2),
        )
        allowed = twin.rollback_to_known_good(
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1)
        )
        assert allowed.code == "ROLLED_BACK", allowed.reason
        assert allowed.detail["crossed_steps"] == ["work-store-1to2"]
        assert twin.head_version == 2
        assert hz_chain.digest_tree(data) == before, "even a granted rollback writes no user data"

    def test_a_schema_neutral_rollback_needs_no_migration_declaration(self, tmp_path: Path) -> None:
        # the minimal control for the test above: with no data-schema move at all, the
        # rollback to the known-good entry is granted on lineage and signature alone
        key = make_key(tmp_path, "hz-image-2026a")
        data = _data(tmp_path)
        ring = valid_ring("hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer", user_data=user_state(data, 1))
        chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest, known_good=True), key),
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1),
        )
        chain.apply_update(
            sign(manifest(version=3, predecessor=chain.head_digest), key),
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1),
        )
        observation = chain.rollback_to_known_good(keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1))
        assert observation.code == "ROLLED_BACK" and observation.applied is True
        assert observation.state is AvailabilityState.AVAILABLE
        assert observation.detail["crossed_steps"] == []

    def test_opt_in_byte_exact_user_data_protection(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        data = _data(tmp_path)
        ring = valid_ring("hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer", user_data=user_state(data, 1))
        assert chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest, known_good=True), key),
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1),
        ).applied
        write_file(data, "notes/meeting.md", "decisions taken after the known-good install\n")
        newer = user_state(data, 1)
        assert chain.apply_update(
            sign(manifest(version=3, predecessor=chain.head_digest, name="herizon-0-3"), key),
            keys=[key], ring=ring, policy=policy(), user_data=newer,
        ).applied
        untouched = hz_chain.digest_tree(data)
        strict = chain.rollback_to_known_good(
            keys=[key], ring=ring, policy=policy(), user_data=newer, protect_newer_user_data=True
        )
        assert strict.code == hz_chain.USER_DATA_TOUCHED
        assert strict.detail["reference_user_data"] == str(chain.entries[0].user_data_digest_before)
        assert hz_chain.digest_tree(data) == untouched
        # control: without the opt-in the same rollback proceeds, data still untouched
        loose = chain.rollback_to_known_good(keys=[key], ring=ring, policy=policy(), user_data=newer)
        assert loose.code == "ROLLED_BACK"
        assert hz_chain.digest_tree(data) == untouched

    def test_rollback_to_the_installed_baseline_uses_the_recorded_reference(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        data = _data(tmp_path)
        ring = valid_ring("hz-image-2026a")
        at_install = user_state(data, 1)
        chain = hz_chain.UpdateChain(channel="developer", user_data=at_install)
        assert chain.baseline_user_data_digest == at_install.digest
        assert chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest), key),
            keys=[key], ring=ring, policy=policy(), user_data=at_install,
        ).applied
        write_file(data, "notes/after-the-update.md", "written by the user after the update\n")
        after = user_state(data, 1)
        # the baseline is the only known-good entry here, so this is rollback-to-genesis
        refused = chain.rollback_to_known_good(
            keys=[key], ring=ring, policy=policy(), user_data=after, protect_newer_user_data=True
        )
        assert refused.code == hz_chain.USER_DATA_TOUCHED
        assert refused.detail["reference_user_data"] == at_install.digest
        assert chain.head_version == 2, "a refused rollback must not move the head"
        assert hz_chain.digest_tree(data) == after.digest
        granted = chain.rollback_to_known_good(keys=[key], ring=ring, policy=policy(), user_data=after)
        assert granted.code == "ROLLED_BACK" and chain.head_version == 1
        assert hz_chain.digest_tree(data) == after.digest

    def test_a_strict_rollback_without_a_recorded_reference_refuses_rather_guesses(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        data = _data(tmp_path)
        chain = hz_chain.UpdateChain(channel="developer")  # no user data observed at install
        assert chain.baseline_user_data_digest is None
        chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest), key),
            keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy(), user_data=user_state(data, 1),
        )
        observation = chain.rollback_to_known_good(
            keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy(),
            user_data=user_state(data, 1), protect_newer_user_data=True,
        )
        assert observation.code == hz_chain.USER_DATA_TOUCHED
        assert observation.detail["reference_user_data"] == "NOT_RECORDED"
        assert "cannot be evaluated" in observation.reason
        assert chain.head_version == 2

    def test_rollback_with_no_known_good_entry_refuses(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer")
        chain.known_good_digest = "sha256:" + "9" * 64  # a device that lost its fallback
        observation = chain.rollback_to_known_good(keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy())
        assert observation.code == hz_chain.ROLLBACK_TARGET_UNKNOWN
        assert observation.applied is False

    def test_a_baseline_without_a_known_good_mark_cannot_start_a_chain(self) -> None:
        with pytest.raises(hz_chain.ChainViolation, match="known-good baseline"):
            hz_chain.UpdateChain(baseline=manifest(version=1, predecessor=hz_chain.GENESIS_DIGEST, known_good=False))

    def test_a_chain_cannot_be_opened_on_a_channel_it_did_not_ship_with(self) -> None:
        with pytest.raises(hz_chain.ChainViolation, match="channel"):
            hz_chain.UpdateChain(baseline=hz_chain.genesis(), channel="stable")
        # control: the same baseline on its own channel opens a chain
        assert hz_chain.UpdateChain(baseline=hz_chain.genesis(), channel="developer").head_version == 1

    def test_rolling_forward_a_signed_stale_ledger_entry_is_still_lineage_checked(self, tmp_path: Path) -> None:
        # an entry that is genuinely in the ledger but not at the head is refused by
        # lineage; the ledger's own knowledge of the entry does not license applying it
        key = make_key(tmp_path, "hz-image-2026a")
        ring = valid_ring("hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer")
        first = sign(manifest(version=2, predecessor=chain.head_digest), key)
        assert chain.apply_update(first, keys=[key], ring=ring, policy=policy()).applied
        second = sign(manifest(version=3, predecessor=chain.head_digest), key)
        assert chain.apply_update(second, keys=[key], ring=ring, policy=policy()).applied
        assert chain.apply_update(first, keys=[key], ring=ring, policy=policy()).code == hz_chain.PARENT_NOT_HEAD

    def test_rolling_back_twice_is_a_no_change_not_a_second_move(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        data = _data(tmp_path)
        ring = valid_ring("hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer", user_data=user_state(data, 1))
        assert chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest, known_good=True), key),
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1)).applied
        assert chain.apply_update(
            sign(manifest(version=3, predecessor=chain.head_digest), key),
            keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1)).applied
        assert chain.rollback_to_known_good(keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1)).applied
        second = chain.rollback_to_known_good(keys=[key], ring=ring, policy=policy(), user_data=user_state(data, 1))
        assert second.code == "NO_CHANGE" and second.applied is False
        assert second.state is AvailabilityState.DEGRADED

    def test_a_persisted_ledger_round_trips_and_reverifies(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        data = _data(tmp_path)
        chain = hz_chain.UpdateChain(channel="developer", user_data=user_state(data, 1))
        assert chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest, known_good=True), key),
            keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy(), user_data=user_state(data, 1)).applied
        path = chain.write(tmp_path / "var" / "lib" / "herizon" / "update-chain.json")
        loaded = hz_chain.UpdateChain.load(path)
        assert loaded.head_digest == chain.head_digest
        assert loaded.known_good_digest == chain.known_good_digest
        assert loaded.baseline_user_data_digest == chain.baseline_user_data_digest
        assert [e.manifest.version for e in loaded.entries] == [2]
        # the reloaded ledger still knows it is already at its known-good entry
        assert loaded.rollback_to_known_good(
            keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy(), user_data=user_state(data, 1)
        ).code == "NO_CHANGE"

    def test_an_edited_ledger_is_refused_on_load(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        data = _data(tmp_path)
        chain = hz_chain.UpdateChain(channel="developer", user_data=user_state(data, 1))
        chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest, known_good=True), key),
            keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy(), user_data=user_state(data, 1))
        blob = json.loads(chain.to_json())
        tampered = json.loads(json.dumps(blob))
        tampered["entries"][0]["manifest"]["version"] = 99
        with pytest.raises(hz_chain.ChainViolation, match="does not match its digest"):
            hz_chain.UpdateChain.from_dict(tampered)
        rewound = json.loads(json.dumps(blob))
        rewound["head_digest"] = rewound["baseline_digest"]
        with pytest.raises(hz_chain.ChainViolation, match="head digest"):
            hz_chain.UpdateChain.from_dict(rewound)
        orphan = json.loads(json.dumps(blob))
        orphan["known_good_digest"] = "sha256:" + "e" * 64
        with pytest.raises(hz_chain.ChainViolation, match="known-good pointer"):
            hz_chain.UpdateChain.from_dict(orphan)
        # control: the untouched ledger loads
        assert hz_chain.UpdateChain.from_dict(blob).head_version == 2

    def test_every_observation_carries_the_unchecked_artifact_axis(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer")
        applied = chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest), key),
            keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy(),
        )
        refused = chain.apply_update(
            sign(manifest(version=3, predecessor="sha256:" + "1" * 64), key),
            keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy(),
        )
        for observation in (applied, refused):
            blob = observation.to_dict()
            assert blob["artifact_axis"]["state"] == "NOT_CHECKED"
            assert "booted device" in blob["artifact_axis"]["reason"] or "built artifact" in blob["artifact_axis"]["reason"]

    def test_a_manifest_that_skips_lineage_cannot_be_constructed(self) -> None:
        with pytest.raises(hz_chain.ChainViolation, match="predecessor_digest"):
            hz_chain.UpdateManifest(
                version=2, name="herizon-0-2", predecessor_digest="not-a-digest",
                artifact_digest="sha256:" + "a" * 64, schema_version=1,
            )
        with pytest.raises(hz_chain.ChainViolation, match="positive int"):
            hz_chain.UpdateManifest(
                version=0, name="herizon-0-0", predecessor_digest=hz_chain.GENESIS_DIGEST,
                artifact_digest="sha256:" + "a" * 64, schema_version=1,
            )

    def test_a_signed_manifest_whose_envelope_is_a_plain_dict_still_verifies(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        chain = hz_chain.UpdateChain(channel="developer")
        envelope = sign(manifest(version=2, predecessor=chain.head_digest), key)
        assert chain.apply_update(envelope.to_dict(), keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy()).applied

    def test_a_migration_declared_but_untested_applies_with_the_gap_said_out_loud(self, tmp_path: Path) -> None:
        key = make_key(tmp_path, "hz-image-2026a")
        data = _data(tmp_path)
        steps = (hz_chain.MigrationStep(source=1, label="work-store-1to2", reversible=True, verified="NOT_CHECKED"),)
        chain = hz_chain.UpdateChain(channel="developer", user_data=user_state(data, 1))
        observation = chain.apply_update(
            sign(manifest(version=2, predecessor=chain.head_digest, schema_version=2, steps=steps), key),
            keys=[key], ring=valid_ring("hz-image-2026a"), policy=policy(), user_data=user_state(data, 2),
        )
        assert observation.applied is True
        assert observation.state is AvailabilityState.DEGRADED
        assert observation.detail["untested_steps"] == ["work-store-1to2"]
        assert "MIGRATION_NOT_TESTED" in [row["code"] for row in chain.audit]


def _data(tmp_path: Path) -> Path:
    root = tmp_path / "userdata"
    root.mkdir(parents=True, exist_ok=True)
    (root / "projects").mkdir(exist_ok=True)
    (root / "projects" / "alpha.json").write_text('{"id": "alpha"}\n', encoding="utf-8", newline="\n")
    return root
