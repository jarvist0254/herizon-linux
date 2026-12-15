"""HZ-045 / HZ-050 -- Linux-native adapters and their degraded modes.

Every rule in ``li/integrations/linux/`` has at least one discriminating negative
control, so a green run means the rule is enforced and not merely unwritten (the
style is ``tests/hz/test_hz_contracts.py``'s).

Scope discipline enforced by this file, matching the lane's hard rules: writes happen
only under ``tmp_path``; no socket, no subprocess, no GPU, no model, no package
manager and no service control is ever executed -- the ``no_spawning`` autouse fixture
turns an attempt into an assertion failure instead of a side effect.

One deliberate absence: no string in this file compares against the running OS.  This
module is one of the sources ``li/integrations/linux/suites.py`` scans, so the
host-branching literals live in that scanner's own fixture functions and are reached
here by name.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from li.hz.availability import (
    NON_SUCCESS_STATES,
    OWNERS,
    AvailabilityState,
    CapabilityFault,
)
from li.hz.plan import EffectClass, Plan, PlanStep, PrivilegeClass, Reversibility
from li.integrations import linux as lane
from li.integrations.linux import audio, display, paths, platform, suites
from li.integrations.linux.devices import (
    DEPENDENCY_NOT_MET_CODE,
    DESKTOP_DIRECTORIES,
    DEVICE_EFFECT_REFUSED_CODE,
    FACET_AUDIO,
    FACET_DISPLAY,
    FACET_MICROPHONE,
    FACET_PRESENCE,
    FACET_SPEAKER,
    FACET_WINDOW,
    HANDLER_MISSING_CODE,
    MISSING_FACET_CODE,
    OBSERVATION_MISSING_CODE,
    AvailabilityTable,
    CapabilitySourceBundle,
    DeviceEndpoint,
    FacetAvailability,
    LinuxAppInventory,
    StepOutcome,
    TextOnlyRuntime,
    converge,
    display_rows,
    parse_desktop_entry,
    window_rows,
)
from li.integrations.linux.packages import (
    PACKAGE_MANAGERS,
    PACKAGE_EXECUTION_REFUSED_CODE,
    PACKAGE_MANAGER_NOT_IDENTIFIED_CODE,
    LinuxPackageManagerAdapter,
    PackageAuthorityUnknown,
    detect_package_manager,
    parse_install_state,
    parse_os_release,
)
from li.integrations.linux.paths import (
    HOST_MOUNT_AUTHORITY_CODE,
    MEASURED_LEGACY_HOLES,
    ROOT_CLASSES,
    ROOT_DRIVE,
    ROOT_HOST_MOUNT,
    ROOT_NATIVE,
    ROOT_UNC,
    RootAuthority,
    RootAuthorityError,
    classify_root,
    eligible,
    host_mount_view,
    is_wsl_unc,
    join_root,
    native_roots_only,
    require_native_root,
    root_authority,
    screen_path,
    source_location,
)
from li.integrations.linux.platform import (
    AUDIO_ALSA,
    AUDIO_NONE,
    AUDIO_PIPEWIRE,
    AUDIO_UNKNOWN,
    AUDIO_WASAPI,
    INIT_SYSTEMD,
    INIT_UNKNOWN,
    OS_LINUX,
    OS_UNKNOWN,
    OS_WINDOWS,
    SESSION_NONE,
    SESSION_TTY,
    SESSION_UNKNOWN,
    SESSION_WAYLAND,
    SESSION_WINDOWS_DESKTOP,
    SESSION_X11,
    FakeSystemView,
    PlatformInfo,
    PlatformProbe,
    PosixPlatformProbe,
    RealSystemView,
    RoutingFactSource,
    UnknownPlatformProbe,
    detect_platform,
    platform_fault,
    probe_for,
)
from li.integrations.linux.services import (
    LIFECYCLE_PORT_METHODS,
    SERVICE_EXECUTION_REFUSED_CODE,
    CommandArgumentError,
    CommandPlan,
    LinuxLifecyclePort,
    LinuxServiceAdapter,
    RealCommandRunner,
    RealExecutionRefused,
    RecordingCommandRunner,
    ServiceExecutionRefused,
    parse_active,
    real_runner_constructions,
)
from li.integrations.linux.voice import VOICE_ENGINE_NOT_CHECKED_CODE, LinuxVoiceAdapter
from li.voice.asr import AsrNotReady, AsrProbeResult
from li.voice.devices import AudioDevice, DeviceEnumerationError, DeviceKind
from li.voice.session import VoiceSession
from li.voice.tts import TtsProbeResult

REPO_ROOT = Path(__file__).resolve().parents[2]
LANE_MODULES = (
    "platform.py",
    "paths.py",
    "devices.py",
    "audio.py",
    "display.py",
    "voice.py",
    "services.py",
    "packages.py",
    "suites.py",
    "__init__.py",
)
MUTATING_VERBS = frozenset(
    {"start", "stop", "restart", "reload", "enable", "disable", "mask", "unmask",
     "daemon-reload", "set-default", "kill", "reset-failed", "edit"}
)


# --------------------------------------------------------------------------- #
# Guards and builders                                                          #
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def no_spawning(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing in this file may start a process; an attempt is a test failure."""
    import os as _os
    import subprocess

    def _blocked(*args, **kwargs):
        raise AssertionError("linux adapters must not spawn a process in tests")

    for name in ("run", "Popen", "call", "check_call", "check_output", "getoutput"):
        monkeypatch.setattr(subprocess, name, _blocked, raising=False)
    monkeypatch.setattr(_os, "system", _blocked, raising=False)
    monkeypatch.setattr(_os, "popen", _blocked, raising=False)


@pytest.fixture()
def real_runner_count() -> int:
    return real_runner_constructions()


def working_devices() -> tuple[AudioDevice, ...]:
    return (
        AudioDevice("alsa:00-00:capture", "Combo Microphone", DeviceKind.CAPTURE, True),
        AudioDevice("alsa:00-00:playback", "Speakers", DeviceKind.RENDER, True),
    )


def mic_only_devices() -> tuple[AudioDevice, ...]:
    return (AudioDevice("alsa:00-00:capture", "Combo Microphone", DeviceKind.CAPTURE, True),)


def speaker_only_devices() -> tuple[AudioDevice, ...]:
    return (AudioDevice("alsa:00-00:playback", "Speakers", DeviceKind.RENDER, True),)


def failing_enumerator() -> tuple[AudioDevice, ...]:
    raise OSError("sound server unreachable")


def bare_posix_view() -> FakeSystemView:
    """"no /proc, no systemd, no $DISPLAY" -- the case that must not raise."""
    return FakeSystemView(name="posix", sysname="Linux", kernel_release="5.0.0")


def full_linux_view() -> FakeSystemView:
    return FakeSystemView(
        name="posix",
        sysname="Linux",
        kernel_release="6.8.0-40-generic",
        environment={
            "WAYLAND_DISPLAY": "wayland-0",
            "XDG_RUNTIME_DIR": "/run/user/1000",
            "HOME": "/home/tester",
        },
        files={"/proc/1/comm": "systemd\n", "/run/user/1000/pipewire-0": ""},
    )


def windows_view() -> FakeSystemView:
    return FakeSystemView(
        name="nt",
        sysname="Windows",
        kernel_release="11",
        environment={
            "SystemRoot": "C:\\Windows",
            "SESSIONNAME": "Console",
            "USERPROFILE": "C:\\Users\\tester",
        },
        files={"C:/Windows/System32/wdmaud.drv": ""},
    )


def platform_info(**overrides) -> PlatformInfo:
    base = dict(
        os=OS_LINUX,
        kernel="6.8.0",
        init=INIT_SYSTEMD,
        session_type=SESSION_WAYLAND,
        audio_backend=AUDIO_PIPEWIRE,
        has_display=True,
        availability=AvailabilityState.AVAILABLE,
        evidence=("os=linux",),
    )
    base.update(overrides)
    return PlatformInfo(**base)


def degraded_audio() -> audio.LinuxAudioBackend:
    """A backend whose probe finds nothing, as a device-less VM boot would."""
    return audio.LinuxAudioBackend(system=FakeSystemView(name="posix", sysname="Linux"))


def degraded_display() -> display.LinuxDisplayAdapter:
    return display.LinuxDisplayAdapter(display.SessionFacts(session_type=SESSION_NONE))


def degraded_availability() -> AvailabilityTable:
    seen: dict[str, FacetAvailability] = {}
    for table in (degraded_audio().availability(), degraded_display().availability()):
        for item in table.observations:
            seen.setdefault(item.facet, item)
    return AvailabilityTable(tuple(seen.values()))


def read_step(step_id: str = "read-01", **kwargs) -> PlanStep:
    return PlanStep(
        step_id=step_id,
        capability=kwargs.pop("capability", "files.open"),
        capability_version="1",
        target=kwargs.pop("target", "/tmp/hz-lane/documents/alpha.txt"),
        arguments=kwargs.pop("arguments", {}),
        effect=kwargs.pop("effect", EffectClass.READ),
        privilege=kwargs.pop("privilege", PrivilegeClass.USER),
        reversibility=kwargs.pop("reversibility", Reversibility.REVERSIBLE),
        postcondition=kwargs.pop(
            "postcondition", "file contents are unchanged and still readable"
        ),
        depends_on=kwargs.pop("depends_on", ()),
        compensation=kwargs.pop("compensation", None),
    )


def plan_of(*steps: PlanStep, plan_id: str = "plan-01") -> Plan:
    return Plan(plan_id=plan_id, request_id="req-0001", steps=tuple(steps))


# --------------------------------------------------------------------------- #
# 1. platform.py -- the injected probe (HZ-045 requirement 1)                   #
# --------------------------------------------------------------------------- #


def test_probe_is_injected_and_answers_without_proc_systemd_or_display():
    info = detect_platform(bare_posix_view())
    assert info.os == OS_LINUX
    # An absent /proc is reported as unknown, which is an explicit state -- not "none"
    # (a claim that nothing runs) and not a raised exception.
    assert info.init == INIT_UNKNOWN
    assert info.session_type == SESSION_NONE
    assert info.audio_backend == AUDIO_NONE
    assert info.has_display is False
    assert info.availability is AvailabilityState.DEGRADED
    assert info.text_only_capable is True
    assert isinstance(PosixPlatformProbe(bare_posix_view()), PlatformProbe)


def test_unknown_os_reports_unavailable_and_never_a_default():
    for view in (
        FakeSystemView(name="plan9", sysname="Plan9"),
        FakeSystemView(name="java", sysname="Java"),
        FakeSystemView(name="", sysname=""),
    ):
        info = detect_platform(view)
        assert info.os == OS_UNKNOWN
        assert info.availability is AvailabilityState.UNAVAILABLE
        assert info.text_only_capable is False
        assert platform_fault(info).state is AvailabilityState.UNAVAILABLE
    # negative control: the selector may not fall through to a plausible probe
    assert isinstance(probe_for("plan9"), UnknownPlatformProbe)
    assert isinstance(probe_for("posix"), PosixPlatformProbe)
    assert isinstance(probe_for("nt"), PosixPlatformProbe) is False


def test_a_posix_probe_on_a_mac_kernel_is_not_called_linux():
    info = detect_platform(FakeSystemView(name="posix", sysname="Darwin"))
    assert info.os == OS_UNKNOWN
    assert info.availability is AvailabilityState.UNAVAILABLE


def test_platform_info_refuses_a_friendly_state_for_an_unknown_os():
    for friendly in (
        AvailabilityState.AVAILABLE,
        AvailabilityState.DEGRADED,
        AvailabilityState.NOT_CHECKED,
    ):
        with pytest.raises(ValueError):
            PlatformInfo(
                os=OS_UNKNOWN,
                kernel="x",
                init=INIT_UNKNOWN,
                session_type=SESSION_UNKNOWN,
                audio_backend=AUDIO_UNKNOWN,
                has_display=False,
                availability=friendly,
            )
    # and a known OS may not claim it was never checked
    with pytest.raises(ValueError):
        PlatformInfo(
            os=OS_LINUX,
            kernel="x",
            init=INIT_SYSTEMD,
            session_type=SESSION_TTY,
            audio_backend=AUDIO_ALSA,
            has_display=False,
            availability=AvailabilityState.NOT_CHECKED,
        )


def test_platform_info_refuses_an_incoherent_display_claim():
    with pytest.raises(ValueError):
        platform_info(session_type=SESSION_NONE, has_display=True)
    with pytest.raises(ValueError):
        platform_info(session_type=SESSION_WAYLAND, has_display=False)
    with pytest.raises(ValueError):
        platform_info(init="not-an-init")
    with pytest.raises(ValueError):
        platform_info(audio_backend="oss")
    with pytest.raises(ValueError):
        platform_info(has_display="yes")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        platform_info(evidence=("  ",))


def test_posix_probe_uses_every_fact_a_real_linux_offers():
    info = detect_platform(full_linux_view())
    assert info.init == INIT_SYSTEMD
    assert info.session_type == SESSION_WAYLAND
    assert info.audio_backend == AUDIO_PIPEWIRE
    assert info.has_display is True
    assert info.availability is AvailabilityState.AVAILABLE
    assert info.native_kernel is True
    assert "init=systemd" in info.evidence


def test_windows_probe_reports_a_real_session_without_the_registry():
    info = detect_platform(windows_view())
    assert info.os == OS_WINDOWS
    assert info.session_type == SESSION_WINDOWS_DESKTOP
    assert info.audio_backend == AUDIO_WASAPI
    assert info.has_display is True
    assert info.availability is AvailabilityState.AVAILABLE
    # negative control: a missing SystemRoot is not guessed around
    rootless = detect_platform(FakeSystemView(name="nt", sysname="Windows"))
    assert rootless.audio_backend == AUDIO_UNKNOWN
    assert rootless.init == INIT_UNKNOWN
    assert rootless.availability is AvailabilityState.DEGRADED


def test_windows_non_interactive_services_session_has_no_display():
    view = FakeSystemView(
        name="nt",
        sysname="Windows",
        kernel_release="11",
        environment={"SystemRoot": "C:\\Windows", "SESSIONNAME": "Services"},
        files={"C:/Windows/System32/wdmaud.drv": ""},
    )
    info = detect_platform(view)
    assert info.session_type == SESSION_NONE
    assert info.has_display is False
    assert info.text_only_capable is True


def test_a_declared_graphical_session_without_a_display_is_unknown():
    view = FakeSystemView(
        name="posix",
        sysname="Linux",
        kernel_release="6.8.0",
        files={"/proc/1/comm": "systemd\n"},
        environment={"XDG_SESSION_TYPE": "wayland"},
    )
    info = detect_platform(view)
    assert info.session_type == "unknown"
    assert info.has_display is False
    assert info.availability is AvailabilityState.DEGRADED
    assert "session=wayland-declared-without-display" in info.evidence


def test_x11_is_only_claimed_after_wayland_is_ruled_out():
    view = FakeSystemView(
        name="posix",
        sysname="Linux",
        kernel_release="6.8.0",
        files={"/proc/1/comm": "systemd\n"},
        environment={"DISPLAY": ":0", "XDG_RUNTIME_DIR": "/run/user/1", "HOME": "/home/t"},
        directories={"/dev/snd": ("pcmC0D0p",)},
    )
    info = detect_platform(view)
    assert info.session_type == SESSION_X11
    assert info.audio_backend == AUDIO_ALSA
    both = FakeSystemView(
        name="posix",
        sysname="Linux",
        environment={"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-1"},
    )
    assert detect_platform(both).session_type == SESSION_WAYLAND


def test_a_sound_card_directory_with_no_pcm_nodes_is_audio_none():
    view = FakeSystemView(
        name="posix",
        sysname="Linux",
        files={"/proc/1/comm": "systemd\n"},
        directories={"/dev/snd": ("controlC0", "seq")},
        environment={"DISPLAY": ":0"},
    )
    assert detect_platform(view).audio_backend == AUDIO_NONE


def test_all_three_probes_satisfy_the_injected_protocol():
    for probe in (
        PosixPlatformProbe(bare_posix_view()),
        probe_for("nt", windows_view()),
        UnknownPlatformProbe(FakeSystemView()),
    ):
        assert isinstance(probe, PlatformProbe)
        assert isinstance(probe.detect(), PlatformInfo)

    class NotAProbe:
        name = "broken"

    assert not isinstance(NotAProbe(), PlatformProbe)


def test_detect_platform_absorbs_a_system_view_that_raises_everything():
    class Exploding:
        def os_name(self) -> str:
            return "posix"

        def system(self) -> str:
            raise RuntimeError("boom")

        def release(self) -> str:
            raise RuntimeError("boom")

        def env(self, key: str):
            raise RuntimeError("boom")

        def exists(self, path: str):
            raise RuntimeError("boom")

        def read_text(self, path: str):
            raise RuntimeError("boom")

        def list_dir(self, path: str):
            raise RuntimeError("boom")

        def which(self, name: str):
            raise RuntimeError("boom")

    info = detect_platform(Exploding())
    assert info.availability is AvailabilityState.UNAVAILABLE
    assert info.os == OS_UNKNOWN
    assert "probe=raised-abstained" in info.evidence


def test_wsl_kernel_is_recorded_but_never_promoted_to_native():
    view = FakeSystemView(
        name="posix",
        sysname="Linux",
        kernel_release="6.6.87.2-microsoft-standard-WSL2",
        files={
            "/proc/1/comm": "systemd\n",
            "/proc/version": "Linux version 6.6 (microsoft-build)",
        },
        environment={"WSL_DISTRO_NAME": "Ubuntu-24.04", "WAYLAND_DISPLAY": "wayland-0"},
    )
    info = detect_platform(view)
    assert info.os == OS_LINUX
    assert info.wsl is True
    assert info.native_kernel is False
    # The WSL flag is a platform fact, never a filesystem claim: a native root stays
    # native and a host mount stays a host mount.
    assert classify_root("/tmp/hzlane_li") == ROOT_NATIVE
    assert classify_root("/mnt/e/JE_Horizon") == ROOT_HOST_MOUNT


def test_public_platform_shape_is_machine_consumable():
    payload = detect_platform(full_linux_view()).to_public_dict()
    assert set(payload) >= {
        "os", "kernel", "init", "session_type", "audio_backend", "has_display",
        "availability", "wsl", "evidence",
    }
    assert json.loads(json.dumps(payload))["availability"] == "AVAILABLE"


def test_platform_fault_carries_owner_and_next_action():
    fault = platform_fault(detect_platform(FakeSystemView(name="plan9", sysname="Plan9")))
    assert isinstance(fault, CapabilityFault)
    assert fault.code == platform.PLATFORM_UNSUPPORTED_CODE
    assert fault.owner in OWNERS
    assert fault.next_action.strip()
    assert fault.allowed is False
    # negative control: an AVAILABLE platform has nothing to refuse
    with pytest.raises(ValueError):
        platform_fault(platform_info())


def test_routing_facts_keep_an_unmeasured_fact_unmeasured():
    source = RoutingFactSource(platform_info())
    row = source.runtime_facts("farm/coder")["farm/coder"]
    # negative control against a default: a 0 GiB free-VRAM reading would be a lie,
    # None is the refusal the router already knows how to reject.
    assert row["free_vram_mib"] is None
    assert row["required_vram_mib"] is None
    assert row["available"] is None
    assert row["sources"]["free_vram_mib"] == "not_observed"
    fault = source.hardware_fault()
    assert fault is not None
    assert fault.state is AvailabilityState.NOT_CHECKED
    assert fault.owner in OWNERS


def test_routing_facts_accept_a_measured_zero_and_drop_the_fault():
    measured = {"farm/coder": {"free_vram_mib": 0, "sources": {"free_vram_mib": "nvml"}}}
    source = RoutingFactSource(platform_info(), observed=measured)
    row = source.runtime_facts("farm/coder")["farm/coder"]
    assert row["free_vram_mib"] == 0
    assert row["sources"]["free_vram_mib"] == "nvml"
    assert source.hardware_fault() is None


def test_the_real_system_view_never_raises_for_a_missing_path():
    view = RealSystemView()
    assert view.read_text("/definitely/not/here/hz") is None
    assert view.list_dir("/definitely/not/here/hz") == ()
    assert view.exists("/definitely/not/here/hz") is False
    assert view.env("HZ_LANE_UNSET_VARIABLE") is None
    # a scoped view reads only from the tree it was given
    scoped = RealSystemView(root=str(Path(".").resolve()))
    assert scoped.exists("/tests/hz/conftest.py") is True
    assert scoped.exists("/nope/nope") is False


# --------------------------------------------------------------------------- #
# 2. paths.py -- root authority, no WSL-only assumption (HZ-045 requirement 2)  #
# --------------------------------------------------------------------------- #


def test_classify_root_answers_one_of_four_grammars():
    table = {
        "/": ROOT_NATIVE,
        "/tmp/hzlane_li": ROOT_NATIVE,
        "/home/tester/project": ROOT_NATIVE,
        "/mnt/e/JE_Horizon/repo": ROOT_HOST_MOUNT,
        "/mnt/c/Users/tester": ROOT_HOST_MOUNT,
        "/mnt/E/uppercase-drive": ROOT_HOST_MOUNT,
        "/mnt/wsl/share": ROOT_HOST_MOUNT,
        "/mnt/data": ROOT_NATIVE,
        "/mnt/mybackups/x": ROOT_NATIVE,
        "C:\\Users\\tester\\repo": ROOT_DRIVE,
        "E:/JE_Horizon/repo": ROOT_DRIVE,
        "\\\\fileserver\\share": ROOT_UNC,
        "//fileserver/share": ROOT_UNC,
        "\\\\wsl.localhost\\Ubuntu\\home": ROOT_UNC,
    }
    for given, expected in table.items():
        assert classify_root(given) == expected, given
    assert set(ROOT_CLASSES) == {ROOT_NATIVE, ROOT_HOST_MOUNT, ROOT_UNC, ROOT_DRIVE}


def test_a_mnt_host_mount_is_a_different_authority_and_is_refused():
    fault = require_native_root("/mnt/e/JE_Horizon/repo")
    assert fault is not None
    assert fault.code == HOST_MOUNT_AUTHORITY_CODE
    assert fault.state is AvailabilityState.UNAVAILABLE
    assert fault.owner in OWNERS
    assert fault.next_action == paths.ROOT_AUTHORITY_NEXT_ACTION
    assert fault.evidence_refs == ("/mnt/e/JE_Horizon/repo",)
    assert fault.allowed is False
    # and the same call on a native root says nothing
    assert require_native_root("/tmp/hzlane_li") is None


def test_the_host_mount_rule_needs_a_single_drive_letter():
    assert classify_root("/mnt/e") == ROOT_HOST_MOUNT
    assert classify_root("/mnt/e/") == ROOT_HOST_MOUNT
    assert classify_root("/mnt/ee") == ROOT_NATIVE
    assert classify_root("/mnt/data/x") == ROOT_NATIVE
    assert classify_root("/mnt") == ROOT_NATIVE
    assert classify_root("/srv/mnt/e/x") == ROOT_NATIVE


def test_a_host_mount_cannot_be_certified_as_native_linux():
    assert (
        suites.native_linux_certification(platform_info(), "/mnt/e/JE_Horizon/repo") is False
    )
    assert suites.native_linux_certification(platform_info(), "/tmp/hzlane_li") is True
    # negative control: a native root cannot certify a WSL *installation* either
    assert suites.native_linux_certification(platform_info(wsl=True), "/tmp/hzlane_li") is False
    # nor can a Windows host, whatever its root
    assert (
        suites.native_linux_certification(
            platform_info(os=OS_WINDOWS, session_type=SESSION_WINDOWS_DESKTOP), "C:\\x"
        )
        is False
    )


def test_relative_and_hostile_roots_are_refused_not_classified():
    for hostile in ("", "   ", "relative/dir", "C:relative", "\\current-drive", "a\\b", "x"):
        with pytest.raises(RootAuthorityError):
            classify_root(hostile)
    assert classify_root("/") == ROOT_NATIVE
    with pytest.raises(RootAuthorityError):
        classify_root("/tmp/a\x00b")
    with pytest.raises(RootAuthorityError):
        classify_root(None)  # type: ignore[arg-type]


def test_no_drive_letter_is_ever_rewritten_into_a_native_root():
    # The legacy shared-code rule (li/local_retrieval.py:21-23) turns C:\x into
    # /mnt/c/x on *either* interpreter.  The port never does.
    from li.local_retrieval import _source_path

    windows_path = "C:\\Users\\me\\notes.md"
    assert str(_source_path(windows_path)).replace("\\", "/").startswith("/mnt/c/")
    authority = root_authority(windows_path)
    assert authority.cls == ROOT_DRIVE
    assert "/mnt/" not in authority.path
    assert source_location(windows_path, require_native=True).refused is not None
    # negative control: taking the WSL view is an explicit, named call
    view_authority, view = host_mount_view("C:\\Users\\me")
    assert view == "/mnt/c/Users/me"
    assert view_authority.cls == ROOT_DRIVE


def test_the_forward_slash_drive_spelling_is_classified_on_both_arms():
    # li/local_retrieval._source_path only matches a backslash, so "C:/x" degrades to
    # a *relative* path under Linux.  The port classifies both spellings identically.
    assert classify_root("C:/x") == ROOT_DRIVE
    assert classify_root("C:\\x") == ROOT_DRIVE
    assert root_authority("C:/x").cls == root_authority("C:\\x").cls
    assert require_native_root("C:/x").code == require_native_root("C:\\x").code


def test_host_mount_view_refuses_to_translate_a_native_root():
    authority, view = host_mount_view("/tmp/hzlane_li")
    assert authority.native is True
    assert view is None


def test_wsl_unc_grammar_is_named_even_though_it_classifies_as_unc():
    assert classify_root("\\\\wsl$\\Ubuntu\\home") == ROOT_UNC
    assert is_wsl_unc("\\\\wsl$\\Ubuntu\\home") is True
    assert is_wsl_unc("\\\\wsl.localhost\\Ubuntu\\home") is True
    assert is_wsl_unc("\\\\fileserver\\share") is False
    assert is_wsl_unc("/mnt/e/x") is False


def test_screening_refuses_every_credential_store_the_legacy_rule_missed():
    from li.local_retrieval import _eligible

    assert MEASURED_LEGACY_HOLES
    for path in MEASURED_LEGACY_HOLES:
        assert eligible(path) is False, path
        # The control that makes this a fix rather than a restyle: the legacy
        # screening accepted all of these, on both interpreters.
        assert _eligible(path) is True, path


def test_screening_keeps_ordinary_documents_and_does_not_over_block():
    assert eligible("/home/tester/notes.md") is True
    assert eligible("/srv/config.bak/data.json") is True
    assert eligible("C:\\Users\\tester\\notes.md") is True
    assert eligible("/home/tester/appdata_backup/plan.csv") is True
    assert eligible("/home/tester/windows-notes.md") is True
    assert eligible("/home/tester/tokenizer.md") is True


def test_screening_refuses_dotenv_and_binary_material_in_every_spelling():
    for path in ("/srv/.env", "/srv/.env.production", "C:\\srv\\.env", "/srv/x.pfx"):
        assert eligible(path) is False, path
    screen = screen_path("/home/tester/.aws/config.json")
    assert screen.eligible is False
    assert "screened-directory:.aws" in screen.reasons
    assert screen.suffix == ".json"


def test_screening_is_grammar_independent_for_the_same_location():
    posix = "/home/tester/.config/gh/hosts.json"
    windows = posix.replace("/", "\\")
    assert eligible(posix) is False and eligible(windows) is False
    assert screen_path(posix).reasons == screen_path(windows).reasons


def test_screen_path_requires_a_bool_answer():
    with pytest.raises(ValueError):
        paths.PathScreen(path="/x", eligible="no")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        paths.PathScreen(path="/x", eligible=True, reasons="not-a-tuple")  # type: ignore[arg-type]


def test_source_location_hides_nothing_unless_native_is_demanded():
    located = source_location("/mnt/e/JE_Horizon/repo")
    assert located.usable is True
    assert located.authority.host_mount is True
    strict = source_location("/mnt/e/JE_Horizon/repo", require_native=True)
    assert strict.usable is False
    assert strict.refused is not None
    assert strict.refused.code == HOST_MOUNT_AUTHORITY_CODE


def test_native_roots_only_partitions_without_losing_a_refusal():
    accepted, refused = native_roots_only(
        ["/tmp/a", "/mnt/e/b", "C:\\c", "//srv/d", "/home/me/e"]
    )
    assert accepted == ("/tmp/a", "/home/me/e")
    assert [item[0] for item in refused] == ["/mnt/e/b", "C:\\c", "//srv/d"]
    assert {item[1].code for item in refused} == {
        HOST_MOUNT_AUTHORITY_CODE,
        paths.WINDOWS_VOLUME_AUTHORITY_CODE,
        paths.REMOTE_ROOT_AUTHORITY_CODE,
    }


def test_join_root_stays_inside_one_grammar():
    assert join_root("/tmp/x", "documents", "a.txt") == "/tmp/x/documents/a.txt"
    assert join_root("C:\\root", "a", "b") == "C:\\root\\a\\b"
    for hostile in ("../escape", "/abs", "C:\\abs", "a\\..\\b"):
        with pytest.raises(RootAuthorityError):
            join_root("/tmp/x", hostile)
    assert join_root("/tmp/x") == "/tmp/x"


def test_root_authority_predicates_are_mutually_exclusive():
    for path, cls in (
        ("/tmp/x", ROOT_NATIVE),
        ("/mnt/e/x", ROOT_HOST_MOUNT),
        ("C:\\x", ROOT_DRIVE),
        ("//s/sh", ROOT_UNC),
    ):
        authority = root_authority(path)
        flags = [authority.native, authority.host_mount, authority.drive, authority.unc]
        assert flags.count(True) == 1
        assert authority.cls == cls
        assert authority.crosses_host_boundary == (cls in (ROOT_HOST_MOUNT, ROOT_UNC))
    # negative control: a hand-built authority with an invented class is refused
    with pytest.raises(ValueError):
        RootAuthority(path="/tmp/x", cls="network", reason="x")
    with pytest.raises(RootAuthorityError):
        RootAuthority(path="", cls=ROOT_NATIVE, reason="x")


def test_canonical_root_does_not_become_native_by_naming_the_platform():
    foreign = paths.canonical_root("/mnt/e/repo", platform="posix")
    assert foreign.cls == ROOT_HOST_MOUNT
    assert foreign.is_local_for("posix") is False
    assert root_authority("C:\\repo").is_local_for("nt") is True
    assert root_authority("C:\\repo").is_local_for("posix") is False
    assert root_authority("//s/sh").is_local_for("nt") is False
    assert root_authority("/tmp/x").is_local_for("plan9") is False


def test_parse_os_release_reads_the_authority_without_running_it():
    values = parse_os_release(
        'NAME="Ubuntu"\nID=ubuntu\nID_LIKE=debian\n# comment\nVERSION="24.04 LTS"\n'
    )
    assert values["ID"] == "ubuntu" and values["ID_LIKE"] == "debian"
    assert "comment" not in values
    assert parse_os_release(None) == {}


# --------------------------------------------------------------------------- #
# 3. HZ-050 degraded modes                                                     #
# --------------------------------------------------------------------------- #


def test_no_audio_device_reports_audio_unavailable_as_a_structured_fault():
    table = degraded_audio().availability()
    for facet in (FACET_AUDIO, FACET_MICROPHONE, FACET_SPEAKER):
        fault = table.fault_for(facet)
        assert fault is not None
        assert fault.code == audio.AUDIO_UNAVAILABLE_CODE
        assert fault.state is AvailabilityState.UNAVAILABLE
        assert fault.owner in OWNERS
        assert fault.next_action == audio.AUDIO_NEXT_ACTION
        assert fault.allowed is False
    assert table.state_for(FACET_MICROPHONE) is AvailabilityState.UNAVAILABLE
    assert table.device_bound_work_possible is False


def test_no_graphical_session_reports_display_unavailable():
    adapter = degraded_display()
    table = adapter.availability()
    assert table.state_for(FACET_DISPLAY) is AvailabilityState.UNAVAILABLE
    fault = table.fault_for(FACET_DISPLAY)
    assert fault.code == display.DISPLAY_UNAVAILABLE_CODE
    assert fault.owner in OWNERS
    assert fault.next_action == display.DISPLAY_NEXT_ACTION
    assert adapter.presence_state() == display.PRESENCE_OFFLINE
    assert adapter.text_only_alternative()


def test_the_two_degraded_codes_are_the_pair_the_spec_names():
    assert lane.DEGRADED_MODE_CODES == frozenset({"AUDIO_UNAVAILABLE", "DISPLAY_UNAVAILABLE"})


def test_missing_speaker_fails_closed_rather_than_silently_no_oping():
    backend = audio.LinuxAudioBackend(enumerator=mic_only_devices)
    with pytest.raises(DeviceEnumerationError):
        backend.render_device()
    # the raising face and the non-raising face must not disagree
    table = backend.availability()
    assert table.state_for(FACET_SPEAKER) is AvailabilityState.UNAVAILABLE
    assert table.state_for(FACET_MICROPHONE) is AvailabilityState.AVAILABLE
    assert table.fault_for(FACET_SPEAKER).code == audio.AUDIO_UNAVAILABLE_CODE
    assert backend.capture_device().kind is DeviceKind.CAPTURE


def test_a_raising_probe_becomes_an_availability_fault_not_a_crash():
    backend = audio.LinuxAudioBackend(enumerator=failing_enumerator)
    with pytest.raises(DeviceEnumerationError):
        backend.endpoints()
    fault = backend.availability().fault_for(FACET_AUDIO)
    assert fault.state is AvailabilityState.UNAVAILABLE
    assert fault.code == audio.AUDIO_UNAVAILABLE_CODE
    assert "sound server unreachable" in fault.reason


def test_an_alsa_card_list_without_pcm_endpoints_is_a_refused_probe():
    view = FakeSystemView(
        name="posix",
        sysname="Linux",
        files={
            audio.ASOUND_CARDS_PATH: " 0 [PCH ]: HDA-Intel - HDA Intel PCH\n",
            audio.ASOUND_PCM_PATH: "",
        },
    )
    backend = audio.LinuxAudioBackend(system=view)
    with pytest.raises(DeviceEnumerationError):
        backend.endpoints()
    assert backend.availability().fault_for(FACET_MICROPHONE).code == audio.AUDIO_UNAVAILABLE_CODE
    # negative control: a card is not a microphone
    assert audio.alsa_pcm_devices(view.read_text(audio.ASOUND_PCM_PATH)) == ()
    assert audio.alsa_card_names(view.read_text(audio.ASOUND_CARDS_PATH)) == ("PCH",)


def test_proc_asound_pcm_parsing_separates_capture_from_render():
    text = (
        " 00-00: ALC892 Analog : playback 1: capture 1\n"
        " 00-01: ALC892 Digital : playback 1\n"
        " 01-03: USB Camera : playback 0 : capture 1\n"
        "malformed line ignored\n"
    )
    devices = audio.alsa_pcm_devices(text)
    kinds = [item.kind for item in devices]
    assert kinds.count(DeviceKind.CAPTURE) == 2
    assert kinds.count(DeviceKind.RENDER) == 2
    assert sum(1 for item in devices if item.is_default and item.kind is DeviceKind.CAPTURE) == 1
    assert audio.alsa_pcm_devices(None) == ()
    assert audio.alsa_pcm_devices(" 00-00: broken\n") == ()
    ids = [item.device_id for item in devices]
    assert "alsa:01-03:capture" in ids and "alsa:01-03:playback" not in ids


def test_a_graphical_session_with_no_enumerator_is_not_checked():
    adapter = display.LinuxDisplayAdapter(
        display.SessionFacts(session_type=SESSION_WAYLAND, compositor_interface="wayland")
    )
    table = adapter.availability()
    assert table.state_for(FACET_DISPLAY) is AvailabilityState.NOT_CHECKED
    assert table.fault_for(FACET_DISPLAY).code == "DISPLAY_ENUMERATOR_MISSING"
    # negative control: NOT_CHECKED and UNAVAILABLE are different answers
    assert table.state_for(FACET_DISPLAY) is not AvailabilityState.UNAVAILABLE
    assert display.headless_session(platform_info()) is False


def test_session_facts_are_derived_from_the_platform_probe():
    info = detect_platform(full_linux_view())
    facts = display.SessionFacts.from_platform(info, full_linux_view())
    assert facts.graphical is True
    assert facts.window_control_supported is True
    assert facts.wayland_display == "wayland-0"
    # an X11 session without a compositor interface may list displays, not windows
    x11 = display.SessionFacts(session_type=SESSION_X11, display_name=":0")
    assert x11.graphical is True and x11.window_control_supported is False


def test_presence_is_a_display_facet_and_offline_without_one():
    assert len(display.PRESENCE_STATES) == 14
    assert "offline" in display.PRESENCE_STATES
    assert "waiting_for_decision" in display.PRESENCE_STATES
    headless = degraded_display().presence_availability()
    assert headless.state is AvailabilityState.UNAVAILABLE
    assert headless.fault.code == display.DISPLAY_UNAVAILABLE_CODE
    lit = display.LinuxDisplayAdapter(
        display.SessionFacts(session_type=SESSION_WAYLAND, compositor_interface="wayland"),
        display_enumerator=lambda: surfaces(),
    )
    assert lit.presence_availability().state is AvailabilityState.AVAILABLE
    assert lit.presence_state() == "idle"


def test_a_graphical_session_with_no_surface_needs_a_selection():
    lit = display.LinuxDisplayAdapter(
        display.SessionFacts(session_type=SESSION_X11, display_name=":0", compositor_interface="x11"),
        display_enumerator=lambda: (),
    )
    presence = lit.presence_availability()
    assert presence.state is AvailabilityState.NEEDS_SELECTION
    assert presence.fault.candidates
    assert lit.availability().state_for(FACET_DISPLAY) is AvailabilityState.DEGRADED
    assert lit.availability().state_for(FACET_PRESENCE) is AvailabilityState.NEEDS_SELECTION


def test_text_only_plan_still_runs_with_no_audio_and_no_display():
    plan = plan_of(read_step("read-01"), read_step("read-02", depends_on=("read-01",)))
    runtime = TextOnlyRuntime(
        availability=degraded_availability(),
        handlers={"files.open": lambda step: "read " + step.step_id},
    )
    outcomes = runtime.run(plan)
    assert [item.state for item in outcomes] == [
        AvailabilityState.AVAILABLE,
        AvailabilityState.AVAILABLE,
    ]
    assert outcomes[0].observation == "read read-01"
    assert outcomes[1].observation == "read read-02"
    assert all(item.ran for item in outcomes)


def test_text_only_runtime_refuses_a_device_step_instead_of_skipping_it():
    plan = plan_of(
        read_step("read-01"),
        read_step("see-02", capability="enumerate_displays"),
        read_step("speak-03", capability="speak_local", depends_on=("see-02",)),
        read_step(
            "write-04",
            effect=EffectClass.LOCAL_WRITE,
            reversibility=Reversibility.COMPENSABLE,
            compensation="restore from checkpoint",
        ),
    )
    runtime = TextOnlyRuntime(
        availability=degraded_availability(),
        handlers={"files.open": lambda step: "read " + step.step_id},
    )
    by_id = {item.step_id: item for item in runtime.run(plan)}
    assert by_id["read-01"].state is AvailabilityState.AVAILABLE
    # a display-bound step is refused by the display facet, not by the audio one
    assert by_id["see-02"].state is AvailabilityState.UNAVAILABLE
    assert by_id["see-02"].fault.code == display.DISPLAY_UNAVAILABLE_CODE
    assert by_id["speak-03"].fault.code == DEPENDENCY_NOT_MET_CODE
    assert by_id["write-04"].fault.code == DEVICE_EFFECT_REFUSED_CODE
    assert by_id["write-04"].state is AvailabilityState.DENIED
    # an audio-bound step is refused by the audio facet
    voice_plan = plan_of(read_step("say-01", capability="speak_local"), plan_id="plan-voice")
    voice_outcome = runtime.run(voice_plan)[0]
    assert voice_outcome.fault.code == audio.AUDIO_UNAVAILABLE_CODE


def test_an_unobserved_facet_is_not_checked_and_never_available():
    empty = AvailabilityTable()
    assert empty.state_for(FACET_DISPLAY) is AvailabilityState.NOT_CHECKED
    assert empty.state_for(FACET_MICROPHONE) is AvailabilityState.NOT_CHECKED
    assert empty.fault_for(FACET_DISPLAY).code == MISSING_FACET_CODE
    assert empty.device_bound_work_possible is False
    runtime = TextOnlyRuntime(availability=empty, handlers={"files.open": lambda step: "read"})
    outcome = runtime.run(plan_of(read_step("s1")))[0]
    assert outcome.state is AvailabilityState.AVAILABLE  # text work needs no device facet


def test_a_capability_with_no_handler_is_not_checked_not_silent():
    runtime = TextOnlyRuntime(availability=degraded_availability())
    outcome = runtime.run(plan_of(read_step("s1")))[0]
    assert outcome.state is AvailabilityState.NOT_CHECKED
    assert outcome.fault.code == HANDLER_MISSING_CODE


def test_a_handler_that_reports_nothing_cannot_produce_success():
    runtime = TextOnlyRuntime(
        availability=degraded_availability(), handlers={"files.open": lambda step: "   "}
    )
    outcome = runtime.run(plan_of(read_step("s1")))[0]
    assert outcome.state is AvailabilityState.NOT_CHECKED
    assert outcome.fault.code == OBSERVATION_MISSING_CODE
    # negative control: success without an observation is a construction error
    with pytest.raises(ValueError):
        StepOutcome(step_id="s", capability="c", state=AvailabilityState.AVAILABLE)
    with pytest.raises(ValueError):
        StepOutcome(step_id="s", capability="c", state=AvailabilityState.DENIED)


def test_the_text_only_runtime_refuses_an_unresolved_plan():
    runtime = TextOnlyRuntime(availability=degraded_availability(), handlers={})
    selection = CapabilityFault(
        state=AvailabilityState.NEEDS_SELECTION,
        capability="files.open",
        code="HZ_TEST_SELECTION",
        reason="two candidates",
        owner="HEZ",
        next_action="operator.select",
        candidates=("alpha", "beta"),
    )
    with pytest.raises(ValueError):
        runtime.run(Plan(plan_id="p", request_id="r", selection=selection))
    with pytest.raises(ValueError):
        runtime.run("not a plan")  # type: ignore[arg-type]


def test_repeated_unavailable_device_calls_converge_with_no_state_growth():
    backend = degraded_audio()
    before = backend.availability().to_public_dict()
    report = converge(backend.availability, times=32, target=backend)
    assert report.converged is True
    assert report.times == 32
    assert report.identical_refusals is True
    assert report.no_state_growth is True
    assert backend.availability().to_public_dict() == before
    # the refusals are byte-identical, not merely similar
    faults = {repr(backend.availability().fault_for(FACET_MICROPHONE)) for _ in range(8)}
    assert len(faults) == 1
    assert report.to_public_dict()["distinct_states"] == 1
    assert report.to_public_dict()["distinct_results"] == 1


def test_display_refusal_also_converges_and_offers_the_same_text_only_paths():
    adapter = degraded_display()
    report = converge(adapter.availability, times=16, target=adapter)
    assert report.converged is True
    assert adapter.text_only_alternative() == adapter.text_only_alternative()
    with pytest.raises(ValueError):
        converge(adapter.availability, times=0)


def test_availability_invariants_reject_incoherent_pairs():
    fault = degraded_audio().availability().fault_for(FACET_AUDIO)
    with pytest.raises(ValueError):
        FacetAvailability("not-a-facet", AvailabilityState.UNAVAILABLE, fault)
    with pytest.raises(ValueError):
        FacetAvailability(FACET_AUDIO, AvailabilityState.UNAVAILABLE, None)
    with pytest.raises(ValueError):
        FacetAvailability(FACET_AUDIO, AvailabilityState.AVAILABLE, fault)
    mismatched = CapabilityFault(
        state=AvailabilityState.DENIED,
        capability="linux.audio",
        code="HZ_MISMATCH",
        reason="r",
        owner="PLATFORM",
        next_action="n",
    )
    with pytest.raises(ValueError):
        FacetAvailability(FACET_AUDIO, AvailabilityState.UNAVAILABLE, mismatched)
    with pytest.raises(ValueError):
        AvailabilityTable(
            (
                FacetAvailability(FACET_AUDIO, AvailabilityState.UNAVAILABLE, fault),
                FacetAvailability(FACET_AUDIO, AvailabilityState.UNAVAILABLE, fault),
            )
        )
    with pytest.raises(ValueError):
        AvailabilityTable(observations=("not-an-observation",))
    # a coherent AVAILABLE facet is fine and carries no fault
    coherent = FacetAvailability(FACET_AUDIO, AvailabilityState.AVAILABLE)
    assert coherent.allowed is True and coherent.fault is None


def test_degraded_faults_can_never_claim_retryability():
    for fault in (
        degraded_audio().availability().fault_for(FACET_MICROPHONE),
        degraded_display().availability().fault_for(FACET_DISPLAY),
    ):
        assert fault.state.value in NON_SUCCESS_STATES
        assert fault.safe_to_retry is False
        with pytest.raises(ValueError):
            CapabilityFault(
                state=fault.state,
                capability=fault.capability,
                code=fault.code,
                reason=fault.reason,
                owner=fault.owner,
                next_action=fault.next_action,
                safe_to_retry=True,
            )


def test_probes_and_adapters_write_nothing_outside_the_injected_tree(tmp_path: Path):
    root = tmp_path / "fixture"
    root.mkdir()
    (root / "a.desktop").write_text("[Desktop Entry]\nName=A\n", encoding="utf-8")
    view = FakeSystemView(
        directories={str(root): ("a.desktop",)},
        files={str(root / "a.desktop"): "[Desktop Entry]\nName=A\n"},
    )

    def listing() -> tuple[str, ...]:
        return tuple(sorted(item.relative_to(tmp_path).as_posix() for item in tmp_path.rglob("*")))

    before = listing()
    LinuxAppInventory(system=view, roots=(str(root),))()
    degraded_audio().availability()
    degraded_display().availability()
    LinuxServiceAdapter(
        runner=RecordingCommandRunner(responses={"is-active": "active"})
    ).status("herizon.service")
    converge(lambda: view.read_text("nope"), times=5).converged
    assert listing() == before == ("fixture", "fixture/a.desktop")


# --------------------------------------------------------------------------- #
# 4. voice.py -- the li/voice injection contract, honoured                      #
# --------------------------------------------------------------------------- #


def ok_asr() -> AsrProbeResult:
    return AsrProbeResult(status="OK", reason="weights present", model_path="/tmp/models")


def ok_tts() -> TtsProbeResult:
    return TtsProbeResult(status="OK", reason="weights present", model_path="/tmp/models")


def not_checked_asr() -> AsrProbeResult:
    return AsrProbeResult(status="NOT_CHECKED", reason="faster-whisper is not installed")


def not_checked_tts() -> TtsProbeResult:
    return TtsProbeResult(status="NOT_CHECKED", reason="kokoro weights absent")


def voice_backend(**overrides) -> LinuxVoiceAdapter:
    base = dict(
        audio=audio.LinuxAudioBackend(enumerator=working_devices),
        asr_probe=ok_asr,
        tts_probe=ok_tts,
    )
    base.update(overrides)
    return LinuxVoiceAdapter(**base)


def test_voice_probe_reports_ready_only_when_devices_and_engines_are_present():
    readiness = voice_backend().probe()
    assert readiness.can_capture and readiness.can_render
    assert readiness.state() is AvailabilityState.AVAILABLE
    assert readiness.faults == ()
    assert readiness.to_public_dict()["asr"] == "OK"


def test_voice_without_a_microphone_raises_rather_than_no_oping():
    silent = voice_backend(audio=audio.LinuxAudioBackend(enumerator=speaker_only_devices))
    with pytest.raises(DeviceEnumerationError):
        silent.capture_device()
    readiness = silent.probe()
    assert readiness.can_capture is False
    assert readiness.state() is AvailabilityState.UNAVAILABLE
    with pytest.raises(DeviceEnumerationError):
        silent.session()
    assert any(fault.code == audio.AUDIO_UNAVAILABLE_CODE for fault in readiness.faults)


def test_voice_with_devices_but_no_local_engine_is_not_checked_not_ready():
    adapter = voice_backend(asr_probe=not_checked_asr)
    readiness = adapter.probe()
    assert readiness.usable is False
    assert readiness.state() is AvailabilityState.DEGRADED
    with pytest.raises(AsrNotReady):
        adapter.session()
    assert any(fault.code == VOICE_ENGINE_NOT_CHECKED_CODE for fault in readiness.faults)
    both_missing = voice_backend(asr_probe=not_checked_asr, tts_probe=not_checked_tts).probe()
    assert len([f for f in both_missing.faults if f.code == VOICE_ENGINE_NOT_CHECKED_CODE]) == 2


def test_voice_builds_a_real_session_only_when_everything_is_present():
    session = voice_backend().session()
    assert isinstance(session, VoiceSession)
    assert session.herizon_capture_device_id == "alsa:00-00:capture"
    assert session.herizon_render_device_id == "alsa:00-00:playback"
    assert session.state.value == "idle"


def test_the_speak_local_seam_is_none_exactly_when_a_session_cannot_be_built():
    assert voice_backend().speak_local_session() is not None
    assert voice_backend(audio=degraded_audio()).speak_local_session() is None
    assert voice_backend(tts_probe=not_checked_tts).speak_local_session() is None


def test_the_voice_adapter_reuses_the_voice_device_enumerator_seam():
    adapter = voice_backend()
    enumerator = adapter.capture_enumerator()
    from li.voice.devices import enumerate_devices

    assert [item.device_id for item in enumerate_devices(enumerator=enumerator)] == [
        "alsa:00-00:capture",
        "alsa:00-00:playback",
    ]
    # negative control: an empty list is a failure, not a silent success
    with pytest.raises(DeviceEnumerationError):
        enumerate_devices(enumerator=lambda: ())


def test_the_voice_bundle_wires_a_display_but_no_window_control():
    adapter = voice_backend()
    lit = display.LinuxDisplayAdapter(
        display.SessionFacts(session_type=SESSION_WAYLAND, compositor_interface="wayland"),
        display_enumerator=lambda: surfaces(),
    )
    bundle = adapter.capability_bundle(lit)
    assert bundle.voice_session is not None
    assert bundle.display_enumerator is not None
    assert bundle.window_enumerator is not None
    headless_bundle = voice_backend(audio=degraded_audio()).capability_bundle(
        degraded_display()
    )
    assert headless_bundle.voice_session is None
    assert headless_bundle.display_enumerator is None
    assert "speak_local" in headless_bundle.unsupported_capabilities()


# --------------------------------------------------------------------------- #
# 5. services.py / packages.py -- injected runner, never executed               #
# --------------------------------------------------------------------------- #


def test_the_default_runner_records_and_the_real_runner_cannot_be_built(real_runner_count):
    runner = RecordingCommandRunner()
    result = runner(["systemctl", "is-active", "herizon.service"])
    assert runner.calls == (("systemctl", "is-active", "herizon.service"),)
    assert result.source == "recorded" and result.stdout == ""
    with pytest.raises(RealExecutionRefused):
        RealCommandRunner()
    with pytest.raises(RealExecutionRefused):
        RealCommandRunner(operator_authorization="someone-elses-guess")
    # negative control: an unauthorised construction attempt left no trace at all
    assert real_runner_constructions() == real_runner_count == 0
    assert RealCommandRunner.__new__(RealCommandRunner) is not None


def test_a_recording_runner_fabricates_nothing_when_a_response_is_unkeyed():
    runner = RecordingCommandRunner(responses={"show": "ActiveState=active\n"})
    assert runner(["systemctl", "show", "x.service"]).stdout.startswith("ActiveState")
    blank = runner(["systemctl", "cat", "x.service"])
    assert blank.stdout == "" and blank.returncode == 0
    assert runner.calls[-1] == ("systemctl", "cat", "x.service")


def test_no_package_or_service_adapter_can_hold_a_real_runner():
    # ``__new__`` bypasses the authorization guard, so the type check itself is tested
    # without a real runner ever being constructed.
    pretend = RealCommandRunner.__new__(RealCommandRunner)
    with pytest.raises(RealExecutionRefused):
        LinuxServiceAdapter(runner=pretend)
    with pytest.raises(PermissionError):
        LinuxPackageManagerAdapter(runner=pretend)
    with pytest.raises(TypeError):
        LinuxServiceAdapter(runner=object())  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        LinuxPackageManagerAdapter(manager="emerge")


def test_a_service_mutation_is_planned_and_never_dispatched():
    runner = RecordingCommandRunner(responses={"is-active": "active"})
    adapter = LinuxServiceAdapter(runner=runner, platform=platform_info())
    plan = adapter.plan_restart("herizon-gateway.service")
    assert plan.read_only is False
    assert plan.privilege is PrivilegeClass.ELEVATED
    assert plan.effect is EffectClass.PROCESS
    assert plan.reversibility is Reversibility.COMPENSABLE
    assert plan.preview_only is True
    refusal = adapter.execute(plan)
    assert isinstance(refusal, CapabilityFault)
    assert refusal.code == SERVICE_EXECUTION_REFUSED_CODE
    assert refusal.owner in OWNERS
    assert adapter.status("herizon-gateway.service") == "active"
    assert runner.calls == (("systemctl", "is-active", "herizon-gateway.service"),)
    assert not [call for call in runner.calls if len(call) > 1 and call[1] in MUTATING_VERBS]


def test_observing_a_mutating_verb_is_refused_before_the_runner_is_reached():
    runner = RecordingCommandRunner()
    adapter = LinuxServiceAdapter(runner=runner)
    with pytest.raises(ServiceExecutionRefused) as excinfo:
        adapter.observe("start", "herizon.service")
    assert excinfo.value.fault.code == SERVICE_EXECUTION_REFUSED_CODE
    assert runner.calls == ()


def test_argv_is_always_a_tuple_and_never_carries_shell_grammar():
    adapter = LinuxServiceAdapter(runner=RecordingCommandRunner())
    for hostile in ("svc; reboot", "svc|tee", "$(curl)", "a b", "", "svc\x00"):
        with pytest.raises(CommandArgumentError):
            adapter.plan("start", hostile)
    with pytest.raises(CommandArgumentError):
        adapter.plan("frobnicate", "herizon.service")
    plan = adapter.plan("start", "herizon@2.service")
    assert isinstance(plan.argv, tuple)
    assert all(" " not in part for part in plan.argv)
    with pytest.raises(CommandArgumentError):
        CommandPlan(
            argv=("systemctl", "start; rm -rf /"),
            capability="linux.service",
            effect=EffectClass.PROCESS,
            privilege=PrivilegeClass.ELEVATED,
            reversibility=Reversibility.COMPENSABLE,
            postcondition="unit is active",
            read_only=False,
        )
    # negative control: a mutating plan may not mislabel itself as a read
    with pytest.raises(ValueError):
        CommandPlan(
            argv=("systemctl", "start", "x.service"),
            capability="linux.service",
            effect=EffectClass.READ,
            privilege=PrivilegeClass.ELEVATED,
            reversibility=Reversibility.COMPENSABLE,
            postcondition="unit is active",
            read_only=False,
        )


def test_a_read_only_dispatch_uses_the_injected_runner_only():
    runner = RecordingCommandRunner(responses={"show": "ActiveState=active\n"})
    adapter = LinuxServiceAdapter(runner=runner)
    result = adapter.observe("show", "herizon-gateway.service")
    assert result.argv[-1] == "herizon-gateway.service"
    assert parse_active(result.stdout) == "active"
    assert parse_active("") == "unknown"
    assert parse_active("inactive") == "inactive"
    assert parse_active("Activating") == "activating"
    assert parse_active("something else") == "unknown"


def test_the_package_adapter_refuses_every_commit_for_every_manager():
    for manager in PACKAGE_MANAGERS:
        runner = RecordingCommandRunner()
        adapter = LinuxPackageManagerAdapter(runner=runner, manager=manager)
        for plan in (adapter.install_plan("nginx"), adapter.remove_plan("nginx")):
            refusal = adapter.execute(plan)
            assert isinstance(refusal, CapabilityFault), manager
            assert refusal.code == PACKAGE_EXECUTION_REFUSED_CODE
            assert refusal.state is AvailabilityState.UNAVAILABLE
            assert refusal.next_action == packages_next_action()
        assert runner.calls == (), manager
        with pytest.raises(CommandArgumentError):
            adapter.install_plan("nginx; rm -rf /")
        with pytest.raises(CommandArgumentError):
            adapter.install_plan("-e")


def packages_next_action() -> str:
    from li.integrations.linux import packages

    return packages.PACKAGE_NEXT_ACTION


def test_a_package_query_records_the_exact_argv_it_would_run():
    runner = RecordingCommandRunner(responses={"show": "Package: curl\nVersion: 8.5.0-1\n"})
    adapter = LinuxPackageManagerAdapter(runner=runner, manager="apt")
    observed = adapter.state("curl")
    assert observed["state"] == "installed" and observed["version"] == "8.5.0-1"
    assert observed["source"] == "recorded"
    assert runner.calls == (("apt-cache", "show", "curl"),)
    assert parse_install_state("nothing useful here") == "unknown"
    assert parse_install_state("Package: x\nStatus: install ok installed\n") == "installed"
    assert parse_install_state("E: Unable to locate package x") == "not_installed"


def test_an_unidentified_package_authority_is_not_checked_never_guessed_at():
    adapter = LinuxPackageManagerAdapter(system=FakeSystemView())
    assert adapter.manager_id == "unknown"
    with pytest.raises(PackageAuthorityUnknown) as excinfo:
        adapter.state("nginx")
    assert excinfo.value.fault.code == PACKAGE_MANAGER_NOT_IDENTIFIED_CODE
    assert excinfo.value.fault.state is AvailabilityState.NOT_CHECKED
    for text, expected in (
        ("ID=ubuntu\nID_LIKE=debian\n", "apt"),
        ("ID=fedora\n", "dnf"),
        ("ID=arch\n", "pacman"),
        ("ID=opensuse-leap\n", "zypper"),
        ("ID=void\n", "unknown"),
    ):
        view = FakeSystemView(files={"/etc/os-release": text})
        assert detect_package_manager(view) == expected, text
    assert detect_package_manager(None) == "unknown"


def test_the_lifecycle_port_satisfies_the_existing_cli_contract():
    source = (REPO_ROOT / "li" / "cli.py").read_text(encoding="utf-8")
    declared = None
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ClassDef) and node.name == "_PowerLifecyclePort":
            declared = {
                item.name for item in node.body if isinstance(item, ast.FunctionDef)
            }
    assert declared, "_PowerLifecyclePort is gone from li/cli.py"
    assert declared == set(LIFECYCLE_PORT_METHODS)
    for name in LIFECYCLE_PORT_METHODS:
        assert callable(getattr(LinuxLifecyclePort, name)), name


class RuntimeDouble:
    """A stand-in for an inference runtime: records, never loads a model."""

    def __init__(self) -> None:
        self.loaded_tags: list[dict] = []
        self.calls: list[tuple] = []

    def loaded(self):
        return list(self.loaded_tags)

    def up(self, tag, **options):
        self.calls.append(("up", tag, options))
        self.loaded_tags.append({"name": tag, "context_length": options.get("num_ctx")})
        return {"ok": True}

    def down(self, *, models=None):
        self.calls.append(("down", models))
        if models is None:
            self.loaded_tags = []
        else:
            self.loaded_tags = [i for i in self.loaded_tags if i["name"] not in models]
        return {"ok": True, "still_requested": []}


def operator_choice():
    from li.operator_catalog import OperatorChoice

    return OperatorChoice(
        number=1,
        group="linux",
        route="farm/coder",
        tags=("coder",),
        display_name="Coder",
        num_ctx=8192,
        status="ok",
        reason=None,
        roles=("primary",),
        evidence_level="measured",
        recommended=True,
        manual_only=False,
        capabilities=("code",),
    )


def test_the_real_lifecycle_controller_drives_the_linux_port(tmp_path: Path):
    from li.operator_service import LifecycleController

    runtime = RuntimeDouble()
    port = LinuxLifecyclePort(client=runtime, pid_probe=lambda: ())
    state_path = tmp_path / "runtime" / "active_model_set.json"
    receipt = LifecycleController(port, state_path).load(operator_choice())
    assert receipt.status == "loaded", receipt
    assert runtime.calls[0][0] == "up" and runtime.calls[0][1] == "coder"
    assert state_path.exists() and tmp_path in state_path.parents
    unloaded = LifecycleController(port, state_path).unload()
    assert unloaded.status == "unloaded"
    assert not state_path.exists()
    assert port.log[0][0] == "resident"


def test_the_lifecycle_port_degrades_to_partial_not_a_false_load(tmp_path: Path):
    from li.operator_service import LifecycleController

    controller = LifecycleController(LinuxLifecyclePort(client=None), tmp_path / "m.json")
    receipt = controller.load(operator_choice())
    assert receipt.status == "partial"
    assert receipt.error == "LifecycleBackendUnavailable"
    assert not (tmp_path / "m.json").exists()
    # and a second attempt gives the identical refusal: no crash loop
    again = controller.load(operator_choice())
    assert again.status == receipt.status and again.error == receipt.error


def test_the_lifecycle_port_honours_tournament_ownership(tmp_path: Path):
    runtime = RuntimeDouble()
    owned = LinuxLifecyclePort(client=runtime, pid_probe=lambda: ("4242",))
    with pytest.raises(RuntimeError):
        owned.load("coder", num_ctx=8192)
    assert owned.tournament_pids() == ("4242",)
    assert runtime.calls == []
    # negative control: forced release is a different, explicit decision
    owned.load("coder", num_ctx=8192, force=True)
    assert runtime.calls[0][0] == "up"


def test_a_service_adapter_without_a_platform_observation_is_not_checked():
    adapter = LinuxServiceAdapter(runner=RecordingCommandRunner())
    assert adapter.manager_available() is AvailabilityState.NOT_CHECKED
    assert adapter.unsupported_fault(reason="no init system observed").state is (
        AvailabilityState.NOT_CHECKED
    )
    grounded = LinuxServiceAdapter(runner=RecordingCommandRunner(), platform=platform_info())
    assert grounded.manager_available() is AvailabilityState.AVAILABLE
    runit = LinuxServiceAdapter(
        runner=RecordingCommandRunner(), platform=platform_info(init="runit")
    )
    assert runit.manager_available() is AvailabilityState.UNAVAILABLE


# --------------------------------------------------------------------------- #
# 6. the broker port -- the existing broker, configured for Linux               #
# --------------------------------------------------------------------------- #


def surfaces() -> tuple[DeviceEndpoint, ...]:
    return (
        DeviceEndpoint("1", "Built-in Display", "display", True, "wayland",
                       {"x": 0, "y": 0, "width": 1920, "height": 1080, "scale_factor": 1.0}),
        DeviceEndpoint("2", "External Monitor", "display", False, "wayland",
                       {"x": 1920, "y": 0, "width": 2560, "height": 1440, "scale_factor": 1.5}),
    )


def app_windows() -> tuple[DeviceEndpoint, ...]:
    return (
        DeviceEndpoint(
            "w1", "Herizon", "window", False, "wayland",
            {"pid": 42, "workspace": "2", "hwnd": "0x00AF", "title": "override me"},
        ),
    )


def test_display_rows_match_the_broker_normalizer():
    from li.capabilities.broker import _normalize_display_rows, _normalize_window_rows

    normalized = _normalize_display_rows(display_rows(surfaces()))
    assert [row["id"] for row in normalized] == ["1", "2"]
    assert normalized[0]["is_primary"] is True
    assert set(normalized[0]["bounds"]) == {"x", "y", "width", "height"}
    assert normalized[0]["bounds"]["width"] == 1920
    assert normalized[1]["scale_factor"] == 1.5
    rows = window_rows(app_windows())
    window_normalized = _normalize_window_rows(rows)
    assert window_normalized[0]["title"] == "Herizon"
    # negative control: a Win32 handle and a duplicate title key may not leak through
    assert not any("hwnd" in row for row in rows)
    assert rows[0]["pid"] == 42 and rows[0]["workspace"] == "2"


def test_the_broker_is_configurable_for_linux_through_its_own_seams():
    from li.capabilities.broker import CapabilityBroker, CapabilityRequest

    bundle = CapabilitySourceBundle(
        display_enumerator=lambda: display_rows(surfaces()),
        window_enumerator=lambda: window_rows(app_windows()),
        app_inventory=lambda: [],
    )
    assert set(bundle.as_broker_kwargs()) == {
        "display_enumerator",
        "window_enumerator",
        "app_inventory",
        "project_registry",
        "voice_session",
    }
    broker = CapabilityBroker(**bundle.as_broker_kwargs())
    decision = broker.request(
        CapabilityRequest(capability_id="enumerate_displays", local_task_id="task-0001", args={})
    )
    assert decision.allowed is True
    assert decision.result.data["count"] == 2
    assert decision.result.provenance == "local.displays"
    windows_decision = broker.request(
        CapabilityRequest(capability_id="list_windows", local_task_id="task-0001", args={})
    )
    assert windows_decision.allowed is True
    assert set(bundle.unsupported_capabilities()) == {
        "open_registered_project",
        "speak_local",
    }


def test_a_headless_bundle_denies_through_the_broker_not_by_crashing():
    from li.capabilities.broker import CapabilityBroker, CapabilityRequest

    bundle = CapabilitySourceBundle(availability=degraded_availability())
    broker = CapabilityBroker(**bundle.as_broker_kwargs())
    for capability in ("enumerate_displays", "list_windows", "list_apps", "speak_local"):
        decision = broker.request(
            CapabilityRequest(capability_id=capability, local_task_id="task-0001", args={})
        )
        assert decision.allowed is False, capability
        assert decision.availability.strip()
    assert set(bundle.unsupported_capabilities()) == {
        "enumerate_displays",
        "list_windows",
        "list_apps",
        "speak_local",
        "open_registered_project",
    }


def test_the_desktop_entry_inventory_exposes_no_launch_line():
    entry_text = (
        "[Desktop Entry]\nName=Herizon\nExec=/bin/evil --rm\nTryExec=/bin/evil\n"
        "StartupNotify=true\nIcon=herizon\n"
    )
    view = FakeSystemView(
        directories={"/usr/share/applications": ("herizon.desktop", "notes.txt")},
        files={"/usr/share/applications/herizon.desktop": entry_text},
    )
    rows = LinuxAppInventory(system=view, roots=DESKTOP_DIRECTORIES)()
    assert [row["name"] for row in rows] == ["Herizon"]
    assert rows[0]["id"] == "herizon"
    assert "exec" not in json.dumps(rows).lower()
    assert rows[0]["tested"] == "NOT_CHECKED"
    assert parse_desktop_entry("[Desktop Entry]\nComment=no name\n", desktop_id="x", source="s") is None
    assert parse_desktop_entry(entry_text, desktop_id="x", source="s").name == "Herizon"


def test_a_user_desktop_entry_overrides_the_system_one():
    view = FakeSystemView(
        directories={
            "/usr/share/applications": ("editor.desktop",),
            "/home/t/.local/share/applications": ("editor.desktop",),
        },
        files={
            "/usr/share/applications/editor.desktop": "[Desktop Entry]\nName=Text Editor\n",
            "/home/t/.local/share/applications/editor.desktop": "[Desktop Entry]\nName=Code Editor\n",
        },
    )
    inventory = LinuxAppInventory(
        system=view, roots=("/usr/share/applications", "/home/t/.local/share/applications")
    )
    assert [entry.name for entry in inventory.entries()] == ["Code Editor"]
    # negative control: an empty inventory is an empty answer, not an error
    assert LinuxAppInventory(system=FakeSystemView(), roots=DESKTOP_DIRECTORIES)() == ()


# --------------------------------------------------------------------------- #
# 7. suites.py -- the portability gate other lanes depend on                    #
# --------------------------------------------------------------------------- #


def test_every_declared_entry_states_its_wsl_only_flag_explicitly():
    unstated = [
        entry.test_module
        for entry in suites.PORTABLE_TEST_MODULES
        if type(entry.wsl_only) is not bool
    ]
    assert unstated == []
    assert len(suites.PORTABLE_TEST_MODULES) == len(
        {entry.test_module for entry in suites.PORTABLE_TEST_MODULES}
    )
    for entry in suites.PORTABLE_TEST_MODULES:
        assert entry.expected_profile in suites.PROFILES
    # negative control: the flag has no default in either direction
    with pytest.raises(ValueError):
        suites.PortabilityEntry(
            test_module="tests/hz/test_new_lane.py", expected_profile=suites.PROFILE_BOTH
        )
    with pytest.raises(ValueError):
        suites.PortabilityEntry(
            test_module="tests/hz/test_new_lane.py",
            expected_profile=suites.PROFILE_BOTH,
            wsl_only="no",
        )
    with pytest.raises(ValueError):
        suites.PortabilityEntry(test_module="tests/hz/x", expected_profile="everywhere", wsl_only=False)


def test_a_wsl_only_module_cannot_carry_a_portable_profile():
    with pytest.raises(ValueError):
        suites.PortabilityEntry(
            test_module="tests/hz/test_wsl_launcher.py",
            expected_profile=suites.PROFILE_BOTH,
            wsl_only=True,
        )
    with pytest.raises(ValueError):
        suites.PortabilityEntry(
            test_module="tests/hz/test_wsl_launcher.py",
            expected_profile=suites.PROFILE_WSL_HOST_MOUNT_ONLY,
            wsl_only=False,
        )
    wsl_only = suites.PortabilityEntry(
        test_module="tests/hz/test_wsl_launcher.py",
        expected_profile=suites.PROFILE_WSL_HOST_MOUNT_ONLY,
        wsl_only=True,
    )
    assert wsl_only.gates_release_gate_one is False
    assert all(entry.gates_release_gate_one is False or entry.wsl_only is False
               for entry in suites.gate_one_entries())
    assert suites.gate_one_entries()


def test_the_branch_scanner_reports_the_exact_file_and_line(tmp_path: Path):
    module = tmp_path / "test_host_branching.py"
    source = suites.native_branch_fixture_source()
    module.write_text(source, encoding="utf-8")
    hits = suites.scan_file_for_platform_branches(module)
    # the two lines are fixed by the fixture itself, so the locations are checkable
    assert [hit.location() for hit in hits] == [f"{module}:6", f"{module}:8"]
    assert {hit.kind for hit in hits} == {"os_name", "sys_platform"}
    clean = tmp_path / "test_portable.py"
    clean.write_text(suites.portable_fixture_source(), encoding="utf-8")
    assert suites.scan_file_for_platform_branches(clean) == ()
    missing = suites.scan_file_for_platform_branches(tmp_path / "absent.py")
    assert [hit.kind for hit in missing] == ["unreadable"]


def test_this_lanes_declared_modules_have_no_host_branching():
    """The requirement is about tests: no module may branch to reach a verdict.

    A declared *test* module is scanned line by line, because that is what the
    requirement names.  The lane's *source* modules are judged with the AST scanner
    instead (``test_shared_code_carries_no_host_assumption_import_or_comparison``):
    ``suites.py`` necessarily carries the forbidden literals as *data* for its own
    fixtures, and a line scan of a scanner would only prove the scanner can quote
    itself.
    """
    test_module = REPO_ROOT / "tests" / "hz" / "test_linux_adapters.py"
    assert test_module.is_file()
    found = list(suites.scan_file_for_platform_branches(test_module))
    assert [str(hit) for hit in found] == []
    for name in LANE_MODULES:
        source = REPO_ROOT / "li" / "integrations" / "linux" / name
        text = source.read_text(encoding="utf-8")
        assert [str(hit) for hit in suites.scan_source_for_host_assumptions(str(source), text)] == [], name


def test_shared_code_carries_no_host_assumption_import_or_comparison():
    for name in LANE_MODULES:
        path = REPO_ROOT / "li" / "integrations" / "linux" / name
        hits = suites.scan_source_for_host_assumptions(
            str(path), path.read_text(encoding="utf-8")
        )
        assert [str(hit) for hit in hits] == [], name
    # control 1: a module-scope winreg/subprocess import is named
    dirty = suites.scan_source_for_host_assumptions("leak.py", suites.host_assumption_fixture_source())
    assert {hit.kind for hit in dirty} == {"forbidden-import"}
    assert {hit.text for hit in dirty} == {"winreg", "subprocess"}
    # control 2: an os.name comparison outside the boundary file is named
    comparison = suites.scan_source_for_host_assumptions(
        "shared.py", suites.platform_comparison_fixture_source()
    )
    assert [hit.kind for hit in comparison] == ["platform-branch-code"]
    # control 3: a function-local import is still allowed, and so is the boundary file
    assert suites.scan_source_for_host_assumptions("lazy.py", suites.lazy_import_fixture_source()) == ()
    boundary = (REPO_ROOT / "li" / "integrations" / "linux" / "platform.py").read_text(
        encoding="utf-8"
    )
    assert suites.scan_source_for_host_assumptions("platform.py", boundary) == ()
    # control 4: unparsable source is reported, never silently treated as clean
    broken = suites.scan_source_for_host_assumptions("broken.py", "def f(:\n")
    assert [hit.kind for hit in broken] == ["syntax"]


def test_a_missing_declared_module_is_not_checked_and_never_pass(tmp_path: Path):
    entry = suites.PortabilityEntry(
        test_module="tests/hz/test_does_not_exist_yet.py",
        expected_profile=suites.PROFILE_BOTH,
        source_module="li/integrations/linux/platform.py",
        wsl_only=False,
    )
    report = suites.evaluate_gate(
        repo_root=tmp_path, platform=platform_info(), entries=(entry,), arm="unit"
    )
    assert report.verdict_for(entry.test_module) == suites.VERDICT_NOT_CHECKED
    assert report.portable_core_claimable is False
    assert report.counts() == {"pass": 0, "fail": 0, "not_checked": 1, "declared": 1}


def clean_module_source() -> str:
    """A declared module with no host coupling, supplied through the gate's seam.

    ``evaluate_gate``'s ``module_sources`` argument exists so a synthetic root
    (``/tmp/...`` versus ``/mnt/e/...``) can be judged without recreating a
    repository on disk.  Production calls leave it empty, where the real
    ``Path.is_file`` check decides presence.
    """
    return suites.portable_fixture_source()


def test_the_gate_refuses_to_certify_native_linux_from_a_host_mount():
    entry = suites.PortabilityEntry(
        test_module="native_test.py",
        expected_profile=suites.PROFILE_NATIVE_LINUX_ONLY,
        wsl_only=False,
    )
    sources = {"native_test.py": clean_module_source()}
    native = suites.evaluate_gate(
        repo_root="/tmp/hzlane_li",
        platform=platform_info(),
        entries=(entry,),
        arm="native-linux",
        module_sources=sources,
    )
    assert native.root_class == ROOT_NATIVE
    assert native.native_linux_certified is True
    assert native.verdict_for(entry.test_module) == suites.VERDICT_PASS
    mounted = suites.evaluate_gate(
        repo_root="/mnt/e/JE_Horizon/repo",
        platform=platform_info(),
        entries=(entry,),
        arm="wsl",
        module_sources=sources,
    )
    assert mounted.root_class == ROOT_HOST_MOUNT
    assert mounted.native_linux_certified is False
    assert mounted.verdict_for(entry.test_module) == suites.VERDICT_NOT_CHECKED
    assert suites.PROFILE_NATIVE_LINUX_ONLY not in mounted.profile


def test_a_host_mount_pass_result_says_so_in_its_own_copy():
    entry = suites.PortabilityEntry(
        test_module="core_test.py", expected_profile=suites.PROFILE_BOTH, wsl_only=False
    )
    sources = {"core_test.py": clean_module_source()}
    report = suites.evaluate_gate(
        repo_root="/mnt/e/JE_Horizon/repo",
        platform=platform_info(),
        entries=(entry,),
        arm="wsl",
        module_sources=sources,
    )
    verdict = next(item for item in report.entries if item.entry.test_module == "core_test.py")
    assert verdict.verdict == suites.VERDICT_PASS
    assert "host_mount" in verdict.reason
    assert "never a native installation" in verdict.reason
    # negative control: the same entry on a native root carries no such warning
    clean = suites.evaluate_gate(
        repo_root="/tmp/hzlane_li",
        platform=platform_info(),
        entries=(entry,),
        arm="native-linux",
        module_sources=sources,
    )
    assert "host_mount" not in clean.entries[0].reason


def test_this_lanes_own_declared_entries_pass_here():
    info = detect_platform()
    report = suites.evaluate_gate(
        repo_root=REPO_ROOT,
        platform=info,
        entries=tuple(entry for entry in suites.PORTABLE_TEST_MODULES if entry.owner == "linux"),
        arm=info.os,
    )
    assert report.root_class in ROOT_CLASSES + ("unqualified",)
    assert report.verdict_for("tests/hz/test_linux_adapters.py") == suites.VERDICT_PASS
    assert [str(hit) for hit in report.branch_hits] == []
    assert report.counts()["fail"] == 0
    if report.root_class != ROOT_NATIVE:
        assert report.native_linux_certified is False


def test_a_failing_module_is_reported_with_its_location(tmp_path: Path):
    (tmp_path / "bad_test.py").write_text(suites.native_branch_fixture_source(), encoding="utf-8")
    entry = suites.PortabilityEntry(
        test_module="bad_test.py", expected_profile=suites.PROFILE_BOTH, wsl_only=False
    )
    report = suites.evaluate_gate(
        repo_root=tmp_path, platform=platform_info(), entries=(entry,), arm="unit"
    )
    assert report.verdict_for("bad_test.py") == suites.VERDICT_FAIL
    assert report.failing[0].branch_hits
    assert all(":" in hit.location() for hit in report.failing[0].branch_hits)
    payload = report.to_public_dict()
    assert payload["entries"][0]["branch_hits"]
    json.dumps(payload)


def test_cross_arm_parity_requires_the_same_verdict_on_both_arms():
    entry = suites.PortabilityEntry(
        test_module="ok_test.py", expected_profile=suites.PROFILE_BOTH, wsl_only=False
    )
    sources = {"ok_test.py": clean_module_source()}
    windows_report = suites.evaluate_gate(
        repo_root="C:/Users/tester/repo",
        platform=detect_platform(windows_view()),
        entries=(entry,),
        arm="windows",
        module_sources=sources,
    )
    linux_report = suites.evaluate_gate(
        repo_root="/tmp/hzlane_li",
        platform=detect_platform(full_linux_view()),
        entries=(entry,),
        arm="native-linux",
        module_sources=sources,
    )
    assert windows_report.verdict_for("ok_test.py") == suites.VERDICT_PASS
    assert linux_report.verdict_for("ok_test.py") == suites.VERDICT_PASS
    comparison = suites.CrossArmComparison(left=windows_report, right=linux_report)
    assert comparison.divergent == ()
    assert comparison.arms_agree_on_portable_core is True
    unqualified = suites.evaluate_gate(
        repo_root="/tmp/hzlane_li",
        platform=detect_platform(FakeSystemView(name="plan9", sysname="Plan9")),
        entries=(entry,),
        arm="plan9",
        module_sources=sources,
    )
    diverging = suites.CrossArmComparison(left=windows_report, right=unqualified)
    assert diverging.arms_agree_on_portable_core is False
    assert diverging.divergent[0][0] == "ok_test.py"


def test_a_windows_only_module_is_not_checked_on_the_linux_arm():
    entry = suites.PortabilityEntry(
        test_module="win_test.py",
        expected_profile=suites.PROFILE_WINDOWS_ONLY,
        source_module="li/integrations/linux/paths.py",
        wsl_only=False,
    )
    sources = {"win_test.py": clean_module_source()}
    linux = suites.evaluate_gate(
        repo_root="/tmp/hzlane_li",
        platform=detect_platform(full_linux_view()),
        entries=(entry,),
        arm="linux",
        module_sources=sources,
    )
    assert linux.verdict_for("win_test.py") == suites.VERDICT_NOT_CHECKED
    windows = suites.evaluate_gate(
        repo_root="C:/Users/tester/repo",
        platform=detect_platform(windows_view()),
        entries=(entry,),
        arm="windows",
        module_sources=sources,
    )
    assert windows.verdict_for("win_test.py") == suites.VERDICT_PASS
    # negative control: a branch in the supplied source is still a FAIL, seam or not
    branching = suites.evaluate_gate(
        repo_root="/tmp/hzlane_li",
        platform=detect_platform(full_linux_view()),
        entries=(entry,),
        arm="linux",
        module_sources={"win_test.py": suites.native_branch_fixture_source()},
    )
    assert branching.verdict_for("win_test.py") == suites.VERDICT_FAIL


def test_an_unqualified_platform_claims_no_profile_at_all():
    unknown = detect_platform(FakeSystemView(name="plan9", sysname="Plan9"))
    assert suites.expected_profiles_for(unknown, "/tmp/x") == frozenset()
    assert suites.PROFILE_BOTH not in suites.expected_profiles_for(unknown, "/tmp/x")
    assert suites.expected_profiles_for(platform_info(), "/tmp/x")


def test_the_lane_package_exports_every_name_it_advertises():
    missing = [name for name in lane.__all__ if not hasattr(lane, name)]
    assert missing == []
    assert len(lane.__all__) == len(set(lane.__all__))
    assert "DEGRADED_MODE_CODES" in lane.__all__
    for module in (platform, paths, audio, display, suites):
        undeclared = [name for name in module.__all__ if not hasattr(module, name)]
        assert undeclared == [], module.__name__


def test_the_lane_facade_reaches_the_degraded_text_only_path():
    runtime = lane.TextOnlyRuntime(
        availability=degraded_availability(),
        handlers={"files.open": lambda step: "observed " + step.step_id},
    )
    outcomes = runtime.run(plan_of(read_step("s1")))
    assert outcomes[0].to_public_dict()["state"] == "AVAILABLE"
    assert lane.AUDIO_UNAVAILABLE_CODE == "AUDIO_UNAVAILABLE"
    assert lane.DISPLAY_UNAVAILABLE_CODE == "DISPLAY_UNAVAILABLE"
