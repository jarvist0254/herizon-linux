"""Linux-native adapters (HZ-045) and their degraded modes (HZ-050).

ARCHITECTURE.md §12 lists ``li/integrations/linux/`` as the "if absent" home for
"Desktop, service and package capabilities"; a 2026-09-24 existence check confirmed
the package was absent, so creating it is the prescribed action rather than a
parallel implementation.

HZ-045 asks for a port of seven existing surfaces.  Each one already exposes an
injection seam, so this package *fills the seam* instead of forking the module --
that is the whole design, and it is why there is no second broker, coordinator or
voice session here:

===========================  ==========================================================
Existing surface             Where its Linux port lives, and the seam it uses
===========================  ==========================================================
``li/cli.py`` CLI lifecycle  ``services.LinuxLifecyclePort`` satisfies the method contract
                             of ``_PowerLifecyclePort`` (``cli.py:121-160``:
                             ``tournament_pids``, ``resident``, ``validate_choice``,
                             ``load``, ``unload``, ``release_all``) and is injected into
                             the existing ``li/operator_service.py:435``
                             ``LifecycleController(port, state_path, choices=...)``.
                             ``li/power.py``'s ``/mnt/c/Windows/System32/cmd.exe`` and
                             ``ip route`` probes are replaced by ``platform.SystemView``.
``li/task_coordinator.py``   ``paths.canonical_root`` / ``paths.require_native_root``
                             replace ``work_store.explicit_root``'s implicit
                             ``C:\\ -> /mnt/c`` rewrite with a typed authority, so a
                             state root can be refused rather than re-spelled.
``li/capabilities/broker.py`` ``devices.CapabilitySourceBundle`` supplies the broker's
                             own keyword arguments -- ``display_enumerator``,
                             ``window_enumerator``, ``app_inventory``,
                             ``project_registry``, ``voice_session`` -- in the row
                             shapes ``_normalize_display_rows`` /
                             ``_normalize_window_rows`` accept.  Absence stays a
                             structured deny.
``li/local_retrieval.py``    ``paths.source_location`` / ``paths.screen_path`` replace
                             ``_source_path`` (a WSL-only ``/mnt/<drive>`` rule) and
                             ``_eligible`` (Windows-token-only screening), both
                             measured in ``paths.py``'s docstring.
``li/smart_router.py``       ``platform.RoutingFactSource`` feeds the router's
                             ``runtime`` mapping and keeps an unmeasured fact ``None``
                             with a ``not_observed`` source, matching the router's own
                             "residency is an observed state, not an estimate".
``li/voice/``                ``audio.LinuxAudioBackend`` and ``voice.LinuxVoiceAdapter``
                             implement ``li/voice/devices.py``'s ``Enumerator`` seam;
                             ``VoiceSession`` itself is reused unchanged.
presence                   ``display.LinuxDisplayAdapter.presence_state`` -- presence is
                             a display facet.  ``presenceState.ts`` is the wire
                             authority and has no Python counterpart (``grep -i
                             presence server/gateway.py`` returns nothing), so this
                             mirrors its state names and projects availability onto
                             them rather than running the desktop's state machine.
===========================  ==========================================================

Two rules hold across every module here and each has a test:

* **Fail closed.**  An unknown OS, an unobserved facet, an unidentified package
  authority or a foreign root all produce a
  :class:`li.hz.availability.CapabilityFault` with an owner and a next action.  The
  degraded codes are ``AUDIO_UNAVAILABLE`` (``audio.py``) and ``DISPLAY_UNAVAILABLE``
  (``display.py``); :class:`devices.TextOnlyRuntime` keeps text-only work running and
  :func:`devices.converge` proves a repeated refusal neither changes nor grows state.
* **No host assumption in shared code.**  Only ``platform.py`` may compare against
  the running OS; ``suites.scan_source_for_host_assumptions`` enforces that with an
  AST scan, and ``paths.py`` refuses ``/mnt/<drive>`` as an authority so a WSL run can
  never certify native Linux.

Imports below are ordered leaf-first because the modules form a DAG
(``platform`` -> ``paths`` -> ``devices`` -> ``audio``/``display`` -> ``voice``,
``devices`` -> ``services`` -> ``packages``, and ``suites`` on top); no module here
imports its own package, so none of them can deadlock on partial initialisation.
"""
from __future__ import annotations

from li.integrations.linux.audio import (
    ASOUND_CARDS_PATH,
    ASOUND_PCM_PATH,
    AUDIO_AMBIGUOUS_CODE,
    AUDIO_CAPABILITY,
    AUDIO_NEXT_ACTION,
    AUDIO_UNAVAILABLE_CODE,
    LinuxAudioBackend,
    alsa_card_names,
    alsa_pcm_devices,
)
from li.integrations.linux.devices import (
    DESKTOP_DIRECTORIES,
    DEVICE_BOUND_FACETS,
    DEVICE_EFFECT_REFUSED_CODE,
    FACETS,
    FACET_APP_INVENTORY,
    FACET_AUDIO,
    FACET_DISPLAY,
    FACET_MICROPHONE,
    FACET_NOTIFICATION,
    FACET_PACKAGE,
    FACET_PRESENCE,
    FACET_SERVICE,
    FACET_SPEAKER,
    FACET_WINDOW,
    AvailabilityTable,
    CapabilitySourceBundle,
    ConvergenceReport,
    DeviceEndpoint,
    FacetAvailability,
    LinuxAppEntry,
    LinuxAppInventory,
    StepOutcome,
    TEXT_ONLY_EFFECTS,
    TextOnlyRuntime,
    converge,
    display_rows,
    facet_fault,
    window_rows,
)
from li.integrations.linux.display import (
    COMPOSITOR_NOT_CHECKED_CODE,
    DISPLAY_AMBIGUOUS_CODE,
    DISPLAY_CAPABILITY,
    DISPLAY_NEXT_ACTION,
    DISPLAY_UNAVAILABLE_CODE,
    PRESENCE_HEADLESS_STATES,
    PRESENCE_OFFLINE,
    PRESENCE_STATES,
    SUPPORTED_WINDOW_SESSIONS,
    WINDOW_UNAVAILABLE_CODE,
    LinuxDisplayAdapter,
    SessionFacts,
    headless_session,
)
from li.integrations.linux.packages import (
    OS_RELEASE_PATH,
    PACKAGE_CAPABILITY,
    PACKAGE_EXECUTION_REFUSED_CODE,
    PACKAGE_MANAGER_NOT_IDENTIFIED_CODE,
    PACKAGE_MANAGERS,
    LinuxPackageManagerAdapter,
    PackageAuthorityUnknown,
    check_package_name,
    detect_package_manager,
    parse_install_state,
    parse_os_release,
    parse_version,
)
from li.integrations.linux.paths import (
    HOST_MOUNT_AUTHORITY_CODE,
    MEASURED_LEGACY_HOLES,
    NATIVE_ROOT_REQUIRED_CODE,
    REMOTE_ROOT_AUTHORITY_CODE,
    ROOT_AUTHORITY_NEXT_ACTION,
    ROOT_CLASSES,
    ROOT_DRIVE,
    ROOT_HOST_MOUNT,
    ROOT_NATIVE,
    ROOT_UNC,
    SCREENED_DIRECTORY_TOKENS,
    SCREENED_NAME_TOKENS,
    PathScreen,
    RootAuthority,
    RootAuthorityError,
    SourceLocation,
    canonical_root,
    canonical_spelling,
    classify_root,
    eligible,
    host_mount_view,
    is_host_mount,
    is_wsl_unc,
    join_root,
    native_roots_only,
    require_native_root,
    root_authority,
    screen_path,
    source_location,
)
from li.integrations.linux.platform import (
    AUDIO_BACKENDS,
    GRAPHICAL_SESSIONS,
    INIT_KINDS,
    KNOWN_OPERATING_SYSTEMS,
    OS_LINUX,
    OS_UNKNOWN,
    OS_WINDOWS,
    PLATFORM_UNSUPPORTED_CODE,
    FakeSystemView,
    PlatformInfo,
    PlatformProbe,
    PosixPlatformProbe,
    RealSystemView,
    RoutingFactSource,
    SystemView,
    UnknownPlatformProbe,
    WindowsPlatformProbe,
    detect_platform,
    platform_fault,
    probe_for,
)
from li.integrations.linux.services import (
    LIFECYCLE_PORT_METHODS,
    OPERATOR_AUTHORIZATION_TOKEN,
    SERVICE_CAPABILITY,
    SERVICE_EXECUTION_REFUSED_CODE,
    SERVICE_MANAGER_NOT_CHECKED_CODE,
    SERVICE_NEXT_ACTION,
    CommandArgumentError,
    CommandPlan,
    CommandResult,
    LifecycleBackendUnavailable,
    LinuxLifecyclePort,
    LinuxServiceAdapter,
    RealCommandRunner,
    RealExecutionRefused,
    RecordingCommandRunner,
    ServiceExecutionRefused,
    check_unit,
    parse_active,
    real_runner_constructions,
)
from li.integrations.linux.suites import (
    FORBIDDEN_HOST_IMPORTS,
    GATE_ONE_PROFILES,
    PLATFORM_BOUNDARY_FILES,
    PORTABLE_TEST_MODULES,
    PROFILES,
    PROFILE_BOTH,
    PROFILE_NATIVE_LINUX_ONLY,
    PROFILE_TEXT_ONLY,
    PROFILE_WINDOWS_ONLY,
    PROFILE_WSL_HOST_MOUNT_ONLY,
    VERDICTS,
    VERDICT_FAIL,
    VERDICT_NOT_CHECKED,
    VERDICT_PASS,
    CrossArmComparison,
    EntryVerdict,
    PortabilityEntry,
    PortabilityReport,
    SourceHit,
    evaluate_gate,
    expected_profiles_for,
    gate_one_entries,
    host_assumption_fixture_source,
    lazy_import_fixture_source,
    native_branch_fixture_source,
    native_linux_certification,
    platform_comparison_fixture_source,
    portable_fixture_source,
    scan_file_for_platform_branches,
    scan_source_for_host_assumptions,
    scan_text_for_platform_branches,
)
from li.integrations.linux.voice import (
    VOICE_CAPABILITY,
    VOICE_ENGINE_NOT_CHECKED_CODE,
    VOICE_UNAVAILABLE_CODE,
    LinuxVoiceAdapter,
    VoiceReadiness,
)

#: The degraded-mode codes HZ-050 names, kept importable as one pair.
DEGRADED_MODE_CODES: frozenset[str] = frozenset({AUDIO_UNAVAILABLE_CODE, DISPLAY_UNAVAILABLE_CODE})

__all__ = [
    "DEGRADED_MODE_CODES",
    # audio
    "ASOUND_CARDS_PATH",
    "ASOUND_PCM_PATH",
    "AUDIO_AMBIGUOUS_CODE",
    "AUDIO_CAPABILITY",
    "AUDIO_NEXT_ACTION",
    "AUDIO_UNAVAILABLE_CODE",
    "LinuxAudioBackend",
    "alsa_card_names",
    "alsa_pcm_devices",
    # devices
    "AvailabilityTable",
    "CapabilitySourceBundle",
    "ConvergenceReport",
    "DESKTOP_DIRECTORIES",
    "DEVICE_BOUND_FACETS",
    "DEVICE_EFFECT_REFUSED_CODE",
    "DeviceEndpoint",
    "FACETS",
    "FACET_APP_INVENTORY",
    "FACET_AUDIO",
    "FACET_DISPLAY",
    "FACET_MICROPHONE",
    "FACET_NOTIFICATION",
    "FACET_PACKAGE",
    "FACET_PRESENCE",
    "FACET_SERVICE",
    "FACET_SPEAKER",
    "FACET_WINDOW",
    "FacetAvailability",
    "LinuxAppEntry",
    "LinuxAppInventory",
    "StepOutcome",
    "TEXT_ONLY_EFFECTS",
    "TextOnlyRuntime",
    "converge",
    "display_rows",
    "facet_fault",
    "window_rows",
    # display
    "COMPOSITOR_NOT_CHECKED_CODE",
    "DISPLAY_AMBIGUOUS_CODE",
    "DISPLAY_CAPABILITY",
    "DISPLAY_NEXT_ACTION",
    "DISPLAY_UNAVAILABLE_CODE",
    "LinuxDisplayAdapter",
    "PRESENCE_HEADLESS_STATES",
    "PRESENCE_OFFLINE",
    "PRESENCE_STATES",
    "SUPPORTED_WINDOW_SESSIONS",
    "SessionFacts",
    "WINDOW_UNAVAILABLE_CODE",
    "headless_session",
    # packages
    "OS_RELEASE_PATH",
    "PACKAGE_CAPABILITY",
    "PACKAGE_EXECUTION_REFUSED_CODE",
    "PACKAGE_MANAGER_NOT_IDENTIFIED_CODE",
    "PACKAGE_MANAGERS",
    "LinuxPackageManagerAdapter",
    "PackageAuthorityUnknown",
    "check_package_name",
    "detect_package_manager",
    "parse_install_state",
    "parse_os_release",
    "parse_version",
    # paths
    "HOST_MOUNT_AUTHORITY_CODE",
    "MEASURED_LEGACY_HOLES",
    "NATIVE_ROOT_REQUIRED_CODE",
    "PathScreen",
    "REMOTE_ROOT_AUTHORITY_CODE",
    "ROOT_AUTHORITY_NEXT_ACTION",
    "ROOT_CLASSES",
    "ROOT_DRIVE",
    "ROOT_HOST_MOUNT",
    "ROOT_NATIVE",
    "ROOT_UNC",
    "RootAuthority",
    "RootAuthorityError",
    "SCREENED_DIRECTORY_TOKENS",
    "SCREENED_NAME_TOKENS",
    "SourceLocation",
    "canonical_root",
    "canonical_spelling",
    "classify_root",
    "eligible",
    "host_mount_view",
    "is_host_mount",
    "is_wsl_unc",
    "join_root",
    "native_roots_only",
    "require_native_root",
    "root_authority",
    "screen_path",
    "source_location",
    # platform
    "AUDIO_BACKENDS",
    "FakeSystemView",
    "GRAPHICAL_SESSIONS",
    "INIT_KINDS",
    "KNOWN_OPERATING_SYSTEMS",
    "OS_LINUX",
    "OS_UNKNOWN",
    "OS_WINDOWS",
    "PLATFORM_UNSUPPORTED_CODE",
    "PlatformInfo",
    "PlatformProbe",
    "PosixPlatformProbe",
    "RealSystemView",
    "RoutingFactSource",
    "SystemView",
    "UnknownPlatformProbe",
    "WindowsPlatformProbe",
    "detect_platform",
    "platform_fault",
    "probe_for",
    # services
    "CommandArgumentError",
    "CommandPlan",
    "CommandResult",
    "LIFECYCLE_PORT_METHODS",
    "LifecycleBackendUnavailable",
    "LinuxLifecyclePort",
    "LinuxServiceAdapter",
    "OPERATOR_AUTHORIZATION_TOKEN",
    "RealCommandRunner",
    "RealExecutionRefused",
    "RecordingCommandRunner",
    "SERVICE_CAPABILITY",
    "SERVICE_EXECUTION_REFUSED_CODE",
    "SERVICE_MANAGER_NOT_CHECKED_CODE",
    "SERVICE_NEXT_ACTION",
    "ServiceExecutionRefused",
    "check_unit",
    "parse_active",
    "real_runner_constructions",
    # suites
    "CrossArmComparison",
    "EntryVerdict",
    "FORBIDDEN_HOST_IMPORTS",
    "GATE_ONE_PROFILES",
    "PLATFORM_BOUNDARY_FILES",
    "PORTABLE_TEST_MODULES",
    "PROFILES",
    "PROFILE_BOTH",
    "PROFILE_NATIVE_LINUX_ONLY",
    "PROFILE_TEXT_ONLY",
    "PROFILE_WINDOWS_ONLY",
    "PROFILE_WSL_HOST_MOUNT_ONLY",
    "PortabilityEntry",
    "PortabilityReport",
    "SourceHit",
    "VERDICTS",
    "VERDICT_FAIL",
    "VERDICT_NOT_CHECKED",
    "VERDICT_PASS",
    "evaluate_gate",
    "expected_profiles_for",
    "gate_one_entries",
    "host_assumption_fixture_source",
    "lazy_import_fixture_source",
    "native_branch_fixture_source",
    "native_linux_certification",
    "platform_comparison_fixture_source",
    "portable_fixture_source",
    "scan_file_for_platform_branches",
    "scan_source_for_host_assumptions",
    "scan_text_for_platform_branches",
    # voice
    "VOICE_CAPABILITY",
    "VOICE_ENGINE_NOT_CHECKED_CODE",
    "VOICE_UNAVAILABLE_CODE",
    "VoiceReadiness",
    "LinuxVoiceAdapter",
]
