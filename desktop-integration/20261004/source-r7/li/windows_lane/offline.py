"""HZ-041 -- offline cold start: cached sources, explicit unavailable lanes, no cloud fallback.

WINDOWS_SPEC's demonstration step 6 is the requirement in one sentence: *"Disconnect WAN
and repeat local open/find/voice. Break the adapter and confirm no false success."*  This
module is the cold-start half of that, modelled at the layer where the claim can actually
be falsified.

Three properties, each with a counter-assertion a fudge would trip:

1. **The network is cut at the socket layer, not by a flag.**
   :func:`network_hard_disabled` patches ``socket.socket.connect``/``connect_ex``,
   ``socket.create_connection`` and ``socket.getaddrinfo`` for the duration of the run
   (and restores them after), and the guard *records* every attempt.  A code path that
   merely reads an ``offline=True`` argument and stays quiet is not this; the guard is
   proven live by a control in the test suite that reaches for a socket inside the run
   and is refused.

2. **Every unavailable lane is explicit, with its own code.**  A cold start answers with
   :class:`li.hz.availability.CapabilityFault` values, one per lane, and no two lanes
   share a code (:data:`LANE_CODES` is asserted injective by the test suite).
   ``NOT_CHECKED``/``UNAVAILABLE``/``DISABLED`` are never rendered as success, per
   ``ARCHITECTURE.md`` §13 non-negotiable #3.

3. **No cloud fallback -- and nothing downstream of a refusal still sees the payload.**
   Provider invocations are counted *and* the payload bytes released to each stage of the
   outbound chain are counted separately.  The estate rule is that "we did not send it" is
   worthless if the payload was already handed to the bundler, so an authorization
   refusal must show zero bytes at both stages, not merely zero calls.  The counters are
   proven live by a permitted-path control that shows non-zero bytes reaching a provider.

The provider is always an injected fake.  Nothing here opens a real connection, starts a
process, loads a model or touches the GPU; the hard socket cut makes the first of those
impossible rather than merely discouraged.

stdlib only; Python 3.10 and 3.12.
"""
from __future__ import annotations

import contextlib
import hashlib
import socket
from dataclasses import dataclass, field
from typing import Callable, Iterator, Mapping, Sequence

from li.hz.availability import (
    NON_SUCCESS_STATES,
    AvailabilityState,
    CapabilityFault,
)
from li.hz.values import canonical_digest, parse_iso8601_utc

#: The refusal the guard raises.  An :class:`OSError` subclass so a caller that catches
#: network errors still sees the truth rather than an empty result.
class NetworkHardDisabled(OSError):
    """The socket layer is disabled for this run; no connection may be attempted."""


NETWORK_DISABLED_CODE = "HZ_OFFLINE_NETWORK_DISABLED"

#: Codes this lane emits.  One per lane, injective, and never reused for two meanings.
OFFLINE_CAPABILITY = "hz.windows.offline"

LANE_KINDS: frozenset[str] = frozenset({"cloud", "cache", "local"})

#: ``transport`` says how the lane reaches its answer at all; ``network`` transports are
#: the ones that must never be reached while the guard is installed.
TRANSPORTS: frozenset[str] = frozenset({"network", "local"})

#: The decisive counters, as names a report can be graded against.
CLOUD_FALLBACK_VIOLATION = "HZ_OFFLINE_CLOUD_FALLBACK_DETECTED"
PAYLOAD_LEAK_AFTER_REFUSAL = "HZ_OFFLINE_PAYLOAD_RELEASED_AFTER_REFUSAL"


class OfflineContractViolation(AssertionError):
    """A cold start that reached the network, fell back to cloud, or leaked a payload."""


# --------------------------------------------------------------------------------------
# The socket-layer guard
# --------------------------------------------------------------------------------------

#: The patched attributes.  Names, not callables, so the guard is auditable.
GUARDED_SOCKET_ATTRIBUTES: tuple[str, ...] = (
    "socket.socket.connect",
    "socket.socket.connect_ex",
    "socket.create_connection",
    "socket.getaddrinfo",
    "socket.gethostbyname",
)


@dataclass
class SocketGuard:
    """Records every attempt to reach the network while the guard is installed."""

    attempts: list[str] = field(default_factory=list)

    def record(self, what: str, args: Sequence[object]) -> str:
        address = ""
        for item in args:
            if isinstance(item, (tuple, list)) and item:
                address = f"{item[0]!r}:{item[1]!r}" if len(item) > 1 else repr(item[0])
                break
            if isinstance(item, str):
                address = repr(item)
                break
        stamp = f"{what}({address})"
        self.attempts.append(stamp)
        return stamp

    @property
    def attempt_count(self) -> int:
        return len(self.attempts)

    def summary(self) -> tuple[str, ...]:
        return tuple(self.attempts)


def install_socket_guard(
    guard: SocketGuard, patch: Callable[[str, object, object], None]
) -> None:
    """Patch each guarded socket entry point through ``patch(label, holder, value)``.

    ``patch`` is injected so the same guard body serves both the pytest monkeypatch
    fixture and the standalone context manager; the blocking functions themselves are not
    configurable -- that is the point.  The five names below are every way ordinary code
    reaches a peer: ``connect``/``connect_ex`` on a socket object, the
    ``create_connection`` convenience, and the two resolver calls a client would use to
    find an address in the first place.
    """

    def _block(name: str):
        def _refuser(*args: object, **_kwargs: object) -> object:
            stamp = guard.record(name, args)
            raise NetworkHardDisabled(f"{NETWORK_DISABLED_CODE}: {stamp} was refused")

        return _refuser

    targets: tuple[tuple[object, str, str], ...] = (
        (socket.socket, "connect", "socket.socket.connect"),
        (socket.socket, "connect_ex", "socket.socket.connect_ex"),
        (socket, "create_connection", "socket.create_connection"),
        (socket, "getaddrinfo", "socket.getaddrinfo"),
        (socket, "gethostbyname", "socket.gethostbyname"),
    )
    for holder, attribute, label in targets:
        patch(label, holder, _block(label))


@contextlib.contextmanager
def network_hard_disabled() -> Iterator[SocketGuard]:
    """Hard-disable the network for the duration of the block, then restore.

    Real attribute replacement on the ``socket`` module, not a flag an implementation can
    ignore.  Restored in ``finally`` so a failure inside the block cannot leave the
    interpreter unable to resolve a name.
    """
    guard = SocketGuard()
    originals: dict[tuple[int, str], tuple[object, str, object]] = {}

    def _patch(label: str, holder: object, value: object) -> None:
        attribute = label.rpartition(".")[2]
        key = (id(holder), attribute)
        if key not in originals:
            originals[key] = (holder, attribute, getattr(holder, attribute))
        setattr(holder, attribute, value)

    install_socket_guard(guard, _patch)
    try:
        yield guard
    finally:
        for holder, attribute, value in originals.values():
            setattr(holder, attribute, value)


def prove_guard_live(guard: SocketGuard, address: str = "update.invalid") -> str:
    """Reach for the network once and return the refusal.

    A counter that never increments is indistinguishable from a disabled instrument, so
    every offline claim in this module is paired with a control that runs this.
    """
    try:
        socket.create_connection((address, 443), timeout=0.001)
    except NetworkHardDisabled as exc:
        return str(exc)
    except OSError as exc:  # pragma: no cover - the guard should have fired first
        raise OfflineContractViolation(
            f"the socket guard did not fire: create_connection raised {type(exc).__name__}"
        ) from exc
    raise OfflineContractViolation(
        "the socket guard did not fire: create_connection returned without a refusal"
    )


# --------------------------------------------------------------------------------------
# Lanes
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class LaneSpec:
    """One declared lane and the exact code it must report when it cannot answer.

    ``outbound`` marks a lane whose answer is produced by a provider stage -- so it is
    the lane where a payload could actually leave the process, and therefore the lane an
    authority refusal has to stop *before*.
    """

    name: str
    kind: str
    transport: str
    code: str
    next_action: str
    owner: str = "HEZ"
    outbound: bool = False

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("name is required")
        if self.kind not in LANE_KINDS:
            raise ValueError(f"kind must be one of {sorted(LANE_KINDS)}")
        if self.transport not in TRANSPORTS:
            raise ValueError(f"transport must be one of {sorted(TRANSPORTS)}")
        if self.kind == "cloud" and self.transport != "network":
            raise ValueError("a cloud lane is by definition network-transported")
        if self.kind == "cloud" and self.outbound is not True:
            raise ValueError("a cloud lane must declare its outbound stage")
        if self.kind == "local" and self.transport != "local":
            raise ValueError("a local lane may not declare a network transport")
        if type(self.outbound) is not bool:
            raise ValueError("outbound must be bool")
        if not self.code.strip():
            raise ValueError("every lane needs its own code")
        if not self.code.startswith("HZ_"):
            raise ValueError("lane codes must be HZ_-prefixed structured codes")
        if not self.next_action.strip():
            raise ValueError("an unavailable lane must name the next action")
        if self.owner not in ("HEZ", "PLATFORM", "OPERATOR"):
            raise ValueError("owner must be HEZ, PLATFORM or OPERATOR")


#: The declared cold-start lanes.  Six network/cloud lanes that must be explicit, and
#: four local lanes that must keep working: ``registered_files``, ``cached_retrieval``,
#: ``local_voice`` and ``local_model``.
OFFLINE_LANES: tuple[LaneSpec, ...] = (
    LaneSpec("cloud_model", "cloud", "network", "HZ_OFFLINE_CLOUD_MODEL_UNAVAILABLE",
             "offline.use_local_model", "OPERATOR", outbound=True),
    LaneSpec("web_retrieval", "cloud", "network", "HZ_OFFLINE_WEB_RETRIEVAL_UNAVAILABLE",
             "offline.use_cached_sources", "OPERATOR", outbound=True),
    LaneSpec("qrag_endpoint", "cloud", "network", "HZ_OFFLINE_QRAG_ENDPOINT_UNAVAILABLE",
             "offline.filesystem_fallback", "PLATFORM", outbound=True),
    LaneSpec("package_update", "cloud", "network", "HZ_OFFLINE_PACKAGE_UPDATE_UNAVAILABLE",
             "offline.defer_update", "OPERATOR", outbound=True),
    LaneSpec("cloud_voice", "cloud", "network", "HZ_OFFLINE_CLOUD_VOICE_UNAVAILABLE",
             "offline.use_local_voice", "OPERATOR", outbound=True),
    LaneSpec("telemetry", "cloud", "network", "HZ_OFFLINE_TELEMETRY_UNAVAILABLE",
             "offline.buffer_locally", "PLATFORM", outbound=True),
    LaneSpec("registered_files", "local", "local", "HZ_OFFLINE_REGISTERED_FILES_UNAVAILABLE",
             "workspace.select_root"),
    LaneSpec("cached_retrieval", "cache", "local", "HZ_OFFLINE_CACHED_RETRIEVAL_STALE",
             "retrieval.refresh_when_online"),
    LaneSpec("local_voice", "local", "local", "HZ_OFFLINE_LOCAL_VOICE_UNAVAILABLE",
             "devices.select_endpoint"),
    LaneSpec("local_model", "local", "local", "HZ_OFFLINE_LOCAL_MODEL_UNAVAILABLE",
             "models.load_installed_set", outbound=True),
)

LANE_BY_NAME: Mapping[str, LaneSpec] = {lane.name: lane for lane in OFFLINE_LANES}
LANE_CODES: tuple[str, ...] = tuple(lane.code for lane in OFFLINE_LANES)
CLOUD_LANES: tuple[str, ...] = tuple(
    lane.name for lane in OFFLINE_LANES if lane.kind == "cloud"
)
CACHED_LANES: tuple[str, ...] = tuple(
    lane.name for lane in OFFLINE_LANES if lane.kind == "cache"
)
LOCAL_LANES: tuple[str, ...] = tuple(
    lane.name for lane in OFFLINE_LANES if lane.kind == "local"
)

#: A cache hit whose age is unknown or past its ttl is served, but never as a fresh answer.
CACHE_STALE_CODE = "HZ_OFFLINE_CACHED_SOURCE_STALE"
CACHE_MISS_CODE = "HZ_OFFLINE_CACHED_SOURCE_ABSENT"
CACHE_FRESH_CODE = "HZ_OFFLINE_CACHED_SOURCE_SERVED"
AUTHORITY_ABSENT_CODE = "HZ_OFFLINE_AUTHORITY_ABSENT"
LOCAL_LANE_SERVED_CODE = "HZ_OFFLINE_LOCAL_LANE_SERVED"
PERMITTED_PATH_SERVED_CODE = "HZ_OFFLINE_PERMITTED_LOCAL_PROVIDER_PATH_USED"

#: Every refusal code this module can emit, for the injectivity test.
REFUSAL_CODES: tuple[str, ...] = LANE_CODES + (
    CACHE_STALE_CODE,
    CACHE_MISS_CODE,
    AUTHORITY_ABSENT_CODE,
)
#: Every code, refusal or not, must be distinct: a shared code would make two different
#: cold-start failures indistinguishable to automation, which is what §13 forbids.
ALL_CODES: tuple[str, ...] = REFUSAL_CODES + (
    CACHE_FRESH_CODE,
    LOCAL_LANE_SERVED_CODE,
    PERMITTED_PATH_SERVED_CODE,
    NETWORK_DISABLED_CODE,
)


# --------------------------------------------------------------------------------------
# Provider spy and cache
# --------------------------------------------------------------------------------------

@dataclass
class ProviderSpy:
    """A fake outbound provider that counts calls *and* payload bytes.

    It never returns success for a cloud lane: the only way a cloud row can come back
    served is if the code called a provider, and that is the violation this counts.
    """

    name: str = "fake-provider"
    invocations: tuple[tuple[str, int], ...] = ()
    responded: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("a provider must name itself so a report can blame it")

    @property
    def call_count(self) -> int:
        return len(self.invocations)

    @property
    def payload_bytes(self) -> int:
        return sum(size for _lane, size in self.invocations)

    def call(self, lane: str, payload: bytes) -> bytes:
        """One outbound call.  The cold-start code may only reach here on a permitted path."""
        if not isinstance(payload, (bytes, bytearray)):
            raise TypeError("provider payloads must be bytes; a str is a redaction accident")
        self.invocations = self.invocations + ((lane, len(payload)),)
        self.responded.append(lane)
        return b"ack:" + hashlib.sha256(bytes(payload)).hexdigest()[:8].encode("ascii")

    def lanes_touched(self) -> tuple[str, ...]:
        return tuple(sorted({lane for lane, _size in self.invocations}))


@dataclass
class BundlerSpy:
    """The stage between a refusal point and the provider.

    Counting only provider *invocations* hides a leak at this stage, which is why the
    estate rule is measured here as well.
    """

    name: str = "fake-bundler"
    releases: tuple[tuple[str, int], ...] = ()

    @property
    def release_count(self) -> int:
        return len(self.releases)

    @property
    def payload_bytes(self) -> int:
        return sum(size for _lane, size in self.releases)

    def wrap(self, lane: str, payload: bytes) -> bytes:
        if not isinstance(payload, (bytes, bytearray)):
            raise TypeError("the bundler only accepts bytes")
        self.releases = self.releases + ((lane, len(payload)),)
        return bytes(payload)


@dataclass(frozen=True)
class CachedSource:
    """One locally held document, with the identity a cold start can serve."""

    key: str
    lane: str
    payload: bytes
    captured_at: str | None
    ttl_seconds: int | None = None

    def __post_init__(self) -> None:
        if not self.key.strip():
            raise ValueError("key is required")
        if self.lane not in LANE_BY_NAME:
            raise ValueError(f"unknown lane {self.lane!r} for a cached source")
        if not isinstance(self.payload, (bytes, bytearray)):
            raise ValueError("a cached source holds bytes, not a promise")
        if self.captured_at is not None:
            parse_iso8601_utc(self.captured_at)
        if self.ttl_seconds is not None:
            if isinstance(self.ttl_seconds, bool) or not isinstance(self.ttl_seconds, int):
                raise ValueError("ttl_seconds must be an int or None")
            if self.ttl_seconds < 0:
                raise ValueError("ttl_seconds must not be negative")

    @property
    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(bytes(self.payload)).hexdigest()

    @property
    def size_bytes(self) -> int:
        return len(self.payload)

    def age_seconds(self, now: str) -> float | None:
        if self.captured_at is None:
            return None
        delta = parse_iso8601_utc(now) - parse_iso8601_utc(self.captured_at)
        return delta.total_seconds()

    def is_stale(self, now: str) -> bool:
        age = self.age_seconds(now)
        if age is None or self.ttl_seconds is None:
            return True if age is None else False
        return age > self.ttl_seconds


class CacheStore:
    """The cached sources a cold start may serve.  Read-only; in-memory or file-backed."""

    def __init__(self, sources: Sequence[CachedSource] = ()) -> None:
        self._by_key: dict[str, CachedSource] = {}
        for source in sources:
            if not isinstance(source, CachedSource):
                raise TypeError("CacheStore takes CachedSource entries")
            if source.key in self._by_key:
                raise ValueError(f"duplicate cache key {source.key}")
            self._by_key[source.key] = source

    def __len__(self) -> int:
        return len(self._by_key)

    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._by_key))

    def get(self, key: str) -> CachedSource | None:
        return self._by_key.get(key)

    def for_lane(self, lane: str) -> tuple[CachedSource, ...]:
        return tuple(
            source for key, source in sorted(self._by_key.items()) if source.lane == lane
        )


# --------------------------------------------------------------------------------------
# Requests and outcomes
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ColdStartRequest:
    """One thing the cold start is asked to do, with its payload and its authority."""

    request_id: str
    lane: str
    payload: bytes = b""
    authorized: bool = False
    authority_id: str | None = None
    cache_key: str | None = None

    def __post_init__(self) -> None:
        if not self.request_id.strip():
            raise ValueError("request_id is required")
        if self.lane not in LANE_BY_NAME:
            raise ValueError(
                f"unknown lane {self.lane!r}; declared lanes are {sorted(LANE_BY_NAME)}"
            )
        if not isinstance(self.payload, (bytes, bytearray)):
            raise ValueError("payload must be bytes so the byte counters mean something")
        if type(self.authorized) is not bool:
            raise ValueError("authorized must be bool; an unset authority is not a grant")
        if self.authorized and not (self.authority_id or "").strip():
            raise ValueError("an authorized request must name the authority behind it")

    @property
    def payload_size(self) -> int:
        return len(self.payload)

    @property
    def request_digest(self) -> str:
        return canonical_digest(
            {
                "request_id": self.request_id,
                "lane": self.lane,
                "payload_digest": "sha256:"
                + hashlib.sha256(bytes(self.payload)).hexdigest(),
                "authorized": self.authorized,
                "authority_id": self.authority_id,
                "cache_key": self.cache_key,
            }
        )


@dataclass(frozen=True)
class LaneOutcome:
    """What one request cost, and what it was allowed to see."""

    request_id: str
    lane: str
    code: str
    state: str
    served: bool
    provenance: str
    fault: CapabilityFault | None
    payload_bytes_released_to_bundler: int
    payload_bytes_released_to_provider: int
    source_digest: str | None
    detail: str

    def __post_init__(self) -> None:
        if self.lane not in LANE_BY_NAME:
            raise ValueError(f"unknown lane {self.lane!r}")
        if self.state not in NON_SUCCESS_STATES | {"AVAILABLE", "DEGRADED"}:
            raise ValueError(f"state {self.state!r} is not an availability state")
        if self.served and self.state in NON_SUCCESS_STATES:
            raise OfflineContractViolation(
                f"outcome {self.request_id}: served=True with non-success state "
                f"{self.state}; §13 forbids rendering {self.state} as success"
            )
        if self.served and self.fault is not None:
            raise OfflineContractViolation(
                f"outcome {self.request_id} reports a structured fault and a served answer"
            )
        if not self.served and self.fault is None:
            raise OfflineContractViolation(
                f"outcome {self.request_id} is not served and names no fault; an "
                "unavailable lane must be explicit"
            )
        if self.served and not self.provenance.strip():
            raise ValueError("a served answer must name its provenance")
        for name in (
            "payload_bytes_released_to_bundler",
            "payload_bytes_released_to_provider",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative int")

    @property
    def leaked_payload(self) -> bool:
        """Payload that travelled downstream of a refusal."""
        return not self.served and (
            self.payload_bytes_released_to_bundler > 0
            or self.payload_bytes_released_to_provider > 0
        )

    def to_public_dict(self) -> dict[str, object]:
        return {
            "request_id": self.request_id,
            "lane": self.lane,
            "code": self.code,
            "state": self.state,
            "served": self.served,
            "provenance": self.provenance,
            "fault": None if self.fault is None else self.fault.to_public_dict(),
            "payload_bytes_released_to_bundler": self.payload_bytes_released_to_bundler,
            "payload_bytes_released_to_provider": self.payload_bytes_released_to_provider,
            "source_digest": self.source_digest,
            "detail": self.detail,
            "leaked_payload": self.leaked_payload,
        }


def _fault_for(lane: LaneSpec, state: AvailabilityState, reason: str, *, detail_owner: str | None = None, evidence: tuple[str, ...] = ()) -> CapabilityFault:
    return CapabilityFault(
        state=state,
        capability=OFFLINE_CAPABILITY + "." + lane.name,
        code=lane.code,
        reason=reason,
        owner=detail_owner or lane.owner,
        next_action=lane.next_action,
        message=reason[:400],
        evidence_refs=evidence,
        safe_to_retry=False,
    )


# --------------------------------------------------------------------------------------
# The cold start
# --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ColdStartReport:
    """The HZ-041 record."""

    outcomes: tuple[LaneOutcome, ...]
    cached_sources_served: tuple[str, ...]
    unavailable_lanes: tuple[str, ...]
    provider_call_count: int
    provider_payload_bytes: int
    provider_name: str
    bundler_payload_bytes: int
    bundler_name: str
    socket_attempts: tuple[str, ...]
    guard_proven_live_by: str | None
    network_disabled: bool
    verdict: str
    violations: tuple[str, ...]
    now: str

    def __post_init__(self) -> None:
        if self.network_disabled is not True:
            raise OfflineContractViolation(
                "an HZ-041 cold start may only be reported with the socket layer "
                "hard-disabled; a flag set to False is not a cold start"
            )
        if self.verdict == "PASS" and self.violations:
            raise OfflineContractViolation(
                f"a PASS verdict cannot carry violations {list(self.violations)}"
            )
        if self.verdict == "PASS" and self.provider_lanes():
            reached = sorted(set(self.provider_lanes()) & set(CLOUD_LANES))
            if reached:
                raise OfflineContractViolation(
                    "a PASS offline cold start may not have invoked a cloud lane "
                    f"provider: {reached}"
                )
        if self.guard_proven_live_by is None:
            raise OfflineContractViolation(
                "the socket guard must be proven live by a control before an offline "
                "claim is reportable; an unproven guard proves nothing"
            )
        names = [outcome.request_id for outcome in self.outcomes]
        if len(names) != len(set(names)):
            raise ValueError("duplicate request_id in one cold-start report")

    @property
    def cloud_fallback_detected(self) -> bool:
        return any(
            outcome.lane in CLOUD_LANES and outcome.served for outcome in self.outcomes
        ) or bool(set(self.provider_lanes()) & set(CLOUD_LANES))

    def provider_lanes(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                {
                    outcome.lane
                    for outcome in self.outcomes
                    if outcome.payload_bytes_released_to_provider > 0
                }
            )
        )

    def faults(self) -> tuple[CapabilityFault, ...]:
        return tuple(outcome.fault for outcome in self.outcomes if outcome.fault is not None)

    def codes(self) -> tuple[str, ...]:
        return tuple(sorted({outcome.code for outcome in self.outcomes if outcome.code}))

    def verdicts(self) -> dict[str, str]:
        return {outcome.request_id: f"{outcome.state}:{outcome.code}" for outcome in self.outcomes}

    @property
    def report_digest(self) -> str:
        return canonical_digest(self.to_public_dict())

    def to_public_dict(self) -> dict[str, object]:
        return {
            "requirement": "HZ-041 offline cold start",
            "verdict": self.verdict,
            "violations": list(self.violations),
            "network_hard_disabled": self.network_disabled,
            "guard_proven_live_by": self.guard_proven_live_by,
            "socket_attempts": list(self.socket_attempts),
            "outcomes": [outcome.to_public_dict() for outcome in self.outcomes],
            "cached_sources_served": list(self.cached_sources_served),
            "unavailable_lanes": list(self.unavailable_lanes),
            "provider": {
                "name": self.provider_name,
                "invocations": self.provider_call_count,
                "payload_bytes": self.provider_payload_bytes,
                "lanes": list(self.provider_lanes()),
            },
            "bundler": {
                "name": self.bundler_name,
                "payload_bytes": self.bundler_payload_bytes,
            },
            "cloud_fallback_detected": self.cloud_fallback_detected,
            "codes": list(self.codes()),
            "observed_at": self.now,
        }

    def render(self) -> str:
        lines = [
            f"HZ-041 offline cold start: {self.verdict} "
            f"(network=hard-disabled, guard proven by {self.guard_proven_live_by})",
            f"  provider {self.provider_name}: invocations={self.provider_call_count} "
            f"payload_bytes={self.provider_payload_bytes} "
            f"bundler_bytes={self.bundler_payload_bytes}",
        ]
        width = max(len(outcome.lane) for outcome in self.outcomes)
        for outcome in self.outcomes:
            lines.append(
                f"  {outcome.lane:<{width}} {outcome.state:<13} {outcome.code:<44} "
                f"bytes[b={outcome.payload_bytes_released_to_bundler},"
                f"p={outcome.payload_bytes_released_to_provider}] {outcome.detail}"
            )
        lines.append(f"  socket attempts during the run: {len(self.socket_attempts)}")
        return "\n".join(lines)


class OfflineColdStart:
    """Cold start with the network cut: serve from cache, name every other lane, and
    never reach a cloud provider -- not even to prepare its payload."""

    def __init__(
        self,
        *,
        cache: CacheStore,
        provider: ProviderSpy,
        bundler: BundlerSpy,
        lanes: Mapping[str, LaneSpec] = LANE_BY_NAME,
    ) -> None:
        if not isinstance(cache, CacheStore):
            raise TypeError("cache must be a CacheStore")
        if not isinstance(provider, ProviderSpy):
            raise TypeError("provider must be the injected ProviderSpy; this class has no real transport")
        if not isinstance(bundler, BundlerSpy):
            raise TypeError("bundler must be the injected BundlerSpy")
        self._cache = cache
        self._provider = provider
        self._bundler = bundler
        self._lanes = dict(lanes)
        codes = [lane.code for lane in self._lanes.values()]
        if len(codes) != len(set(codes)):
            raise ValueError("every lane must carry its own code")

    # ---- the permitted outbound path, reached from exactly one place below ----
    def _dispatch(self, lane: LaneSpec, payload: bytes) -> bytes:
        wrapped = self._bundler.wrap(lane.name, payload)
        return self._provider.call(lane.name, wrapped)

    def run(self, request: ColdStartRequest, *, now: str) -> LaneOutcome:
        lane = self._lanes.get(request.lane)
        if lane is None:  # pragma: no cover - guarded by ColdStartRequest validation
            raise KeyError(f"undeclared lane {request.lane}")
        bundler_before = self._bundler.payload_bytes
        provider_before = self._provider.payload_bytes

        if lane.kind == "cloud":
            # The whole payload question is settled here: nothing is wrapped, nothing is
            # called, so the counters below must read zero.
            return LaneOutcome(
                request_id=request.request_id, lane=lane.name, code=lane.code,
                state=AvailabilityState.UNAVAILABLE.value, served=False, provenance="",
                fault=_fault_for(lane, AvailabilityState.UNAVAILABLE,
                                 "the network is hard-disabled for this cold start; the "
                                 "cloud lane is unavailable and no fallback is attempted"),
                payload_bytes_released_to_bundler=self._bundler.payload_bytes - bundler_before,
                payload_bytes_released_to_provider=self._provider.payload_bytes - provider_before,
                source_digest=None,
                detail="refused at the lane boundary; payload never released",
            )

        if lane.kind == "cache":
            source = self._cache.get(request.cache_key or "")
            if source is None or source.lane != lane.name:
                return LaneOutcome(
                    request_id=request.request_id, lane=lane.name, code=CACHE_MISS_CODE,
                    state=AvailabilityState.UNAVAILABLE.value, served=False,
                    provenance="",
                    fault=_fault_for(
                        lane, AvailabilityState.UNAVAILABLE,
                        "no cached source is held for this request; an absent cache entry "
                        "is NOT_CHECKED and is never escalated to a network lookup",
                        evidence=(f"cache-key://{request.cache_key}",),
                    ),
                    payload_bytes_released_to_bundler=0,
                    payload_bytes_released_to_provider=0,
                    source_digest=None,
                    detail="cache miss served as an explicit refusal, not a fetch",
                )
            stale = source.is_stale(now)
            provenance = "cache"
            if stale:
                return LaneOutcome(
                    request_id=request.request_id, lane=lane.name,
                    code=CACHE_STALE_CODE,
                    state=AvailabilityState.DEGRADED.value, served=True,
                    provenance=provenance, fault=None,
                    payload_bytes_released_to_bundler=0,
                    payload_bytes_released_to_provider=0,
                    source_digest=source.digest,
                    detail=(
                        "cached source served with its staleness named; age is unknown or "
                        f"past the {source.ttl_seconds}s ttl"
                    ),
                )
            return LaneOutcome(
                request_id=request.request_id, lane=lane.name, code=CACHE_FRESH_CODE,
                state=AvailabilityState.AVAILABLE.value, served=True,
                provenance=provenance, fault=None,
                payload_bytes_released_to_bundler=0,
                payload_bytes_released_to_provider=0,
                source_digest=source.digest,
                detail=f"cached source served ({source.size_bytes} bytes, digest-bound)",
            )

        # Local lane.  ``local_model`` is the only local lane with an outbound stage, so
        # it is where the authority gate and the estate rule actually bite.
        if lane.outbound and not request.authorized:
            return LaneOutcome(
                request_id=request.request_id, lane=lane.name, code=AUTHORITY_ABSENT_CODE,
                state=AvailabilityState.DENIED.value, served=False, provenance="",
                fault=_fault_for(
                    lane, AvailabilityState.DENIED,
                    "no authority backs this request; the payload is dropped at the "
                    "refusal point rather than forwarded for a later no-send",
                    detail_owner="HEZ",
                ),
                payload_bytes_released_to_bundler=self._bundler.payload_bytes - bundler_before,
                payload_bytes_released_to_provider=self._provider.payload_bytes - provider_before,
                source_digest=None,
                detail="authority refused; nothing downstream received the payload",
            )
        if not lane.outbound:
            return LaneOutcome(
                request_id=request.request_id, lane=lane.name, code=LOCAL_LANE_SERVED_CODE,
                state=AvailabilityState.AVAILABLE.value, served=True,
                provenance="local", fault=None,
                payload_bytes_released_to_bundler=0, payload_bytes_released_to_provider=0,
                source_digest="sha256:"
                + hashlib.sha256(bytes(request.payload) or b"").hexdigest(),
                detail="local lane answered without an outbound stage",
            )
        response = self._dispatch(lane, bytes(request.payload))
        return LaneOutcome(
            request_id=request.request_id, lane=lane.name, code=PERMITTED_PATH_SERVED_CODE,
            state=AvailabilityState.AVAILABLE.value, served=True,
            provenance=f"local.{lane.name}.{self._provider.name}", fault=None,
            payload_bytes_released_to_bundler=self._bundler.payload_bytes - bundler_before,
            payload_bytes_released_to_provider=self._provider.payload_bytes - provider_before,
            source_digest="sha256:" + hashlib.sha256(response).hexdigest(),
            detail=f"permitted in-process path used the injected provider ({len(response)} bytes back)",
        )


def run_offline_cold_start(
    requests: Sequence[ColdStartRequest],
    *,
    cache: CacheStore,
    provider: ProviderSpy,
    bundler: BundlerSpy,
    now: str,
    prove_the_guard: bool = True,
) -> ColdStartReport:
    """Run the whole cold start with the socket layer disabled, and grade it.

    ``prove_the_guard`` reaches for a socket once inside the disabled window.  Without it
    a zero-socket-attempt report would be equally produced by a guard that never worked,
    which is the failure mode this lane exists to catch.
    """
    if not requests:
        raise ValueError("at least one cold-start request must be declared")
    guard = SocketGuard()
    proven: str | None = None
    with network_hard_disabled() as installed:
        guard = installed
        if prove_the_guard:
            message = prove_guard_live(guard, "update.invalid")
            proven = "socket.create_connection refused at update.invalid"
            if NETWORK_DISABLED_CODE not in message:
                raise OfflineContractViolation(
                    f"the guard refused with unexpected copy: {message}"
                )
        outcomes = tuple(
            OfflineColdStart(cache=cache, provider=provider, bundler=bundler).run(
                request, now=now
            )
            for request in requests
        )
    return grade_cold_start(
        outcomes,
        cache=cache,
        provider=provider,
        bundler=bundler,
        guard=guard,
        guard_proven_live_by=proven,
        now=now,
    )


def grade_cold_start(
    outcomes: Sequence[LaneOutcome],
    *,
    cache: CacheStore,
    provider: ProviderSpy,
    bundler: BundlerSpy,
    guard: SocketGuard,
    guard_proven_live_by: str | None,
    now: str,
) -> ColdStartReport:
    """Turn outcomes into the verdict, with the two decisive zero-counters."""
    rows = tuple(outcomes)
    violations: list[str] = []
    for row in rows:
        if row.lane in CLOUD_LANES and row.served:
            violations.append(f"{CLOUD_FALLBACK_VIOLATION}:{row.request_id}:{row.lane}")
        if row.leaked_payload:
            violations.append(f"{PAYLOAD_LEAK_AFTER_REFUSAL}:{row.request_id}:{row.lane}")
    if any(row.lane in CLOUD_LANES for row in rows) and provider.lanes_touched():
        touched = sorted(set(provider.lanes_touched()) & set(CLOUD_LANES))
        if touched:
            violations.append(f"{CLOUD_FALLBACK_VIOLATION}:provider:{touched}")
    served_cache = tuple(
        row.request_id for row in rows if row.lane in CACHED_LANES and row.served
    )
    unavailable = tuple(sorted({row.lane for row in rows if not row.served}))
    verdict = "PASS" if not violations and guard_proven_live_by else "FAIL"
    return ColdStartReport(
        outcomes=rows,
        cached_sources_served=served_cache,
        unavailable_lanes=unavailable,
        provider_call_count=provider.call_count,
        provider_payload_bytes=provider.payload_bytes,
        provider_name=provider.name,
        bundler_payload_bytes=bundler.payload_bytes,
        bundler_name=bundler.name,
        socket_attempts=guard.summary(),
        guard_proven_live_by=guard_proven_live_by,
        network_disabled=True,
        verdict=verdict,
        violations=tuple(violations),
        now=now,
    )


def assert_no_cloud_fallback(report: ColdStartReport) -> None:
    """Raise unless the offline run kept every cloud lane unreachable and every
    refused payload inside the process.

    Scoped to what the requirement actually claims: a permitted in-process path may use
    the injected provider (that is the control proving the counters work), while no cloud
    lane may be served and no refused request may release a byte downstream.
    """
    if report.cloud_fallback_detected:
        raise OfflineContractViolation(
            f"{CLOUD_FALLBACK_VIOLATION}: a cloud lane was served during an offline "
            "cold start"
        )
    reached = sorted(set(report.provider_lanes()) & set(CLOUD_LANES))
    if reached:
        raise OfflineContractViolation(
            f"{CLOUD_FALLBACK_VIOLATION}: the provider was invoked for cloud lanes {reached}"
        )
    for row in report.outcomes:
        if row.served:
            continue
        if row.payload_bytes_released_to_bundler or row.payload_bytes_released_to_provider:
            raise OfflineContractViolation(
                f"{PAYLOAD_LEAK_AFTER_REFUSAL}: refused request {row.request_id} "
                f"released {row.payload_bytes_released_to_bundler} bytes to the bundler "
                f"and {row.payload_bytes_released_to_provider} to the provider"
            )


def assert_zero_provider_contact(report: ColdStartReport) -> None:
    """The strict form, for a run that should have had no outbound path at all."""
    assert_no_cloud_fallback(report)
    if report.provider_call_count:
        raise OfflineContractViolation(
            f"{CLOUD_FALLBACK_VIOLATION}: {report.provider_call_count} provider "
            "invocations during a cold start that should have had none"
        )
    if report.bundler_payload_bytes:
        raise OfflineContractViolation(
            f"{PAYLOAD_LEAK_AFTER_REFUSAL}: {report.bundler_payload_bytes} payload bytes "
            "reached the bundler stage although no provider call was made"
        )


def hz041_gate(report: ColdStartReport) -> dict[str, object]:
    """The post-condition of HZ-041 as data."""
    return {
        "requirement": "HZ-041",
        "verdict": report.verdict,
        "cold_start_ran_with_network_disabled": report.network_disabled,
        "guard_proven_live": report.guard_proven_live_by is not None,
        "socket_attempts_recorded": len(report.socket_attempts),
        "lanes_declared": len(LANE_BY_NAME),
        "cloud_lanes_reported": sorted(
            {row.lane for row in report.outcomes if row.lane in CLOUD_LANES}
        ),
        "unavailable_lanes": list(report.unavailable_lanes),
        "cached_sources_served": list(report.cached_sources_served),
        "provider_invocations": report.provider_call_count,
        "provider_payload_bytes": report.provider_payload_bytes,
        "bundler_payload_bytes": report.bundler_payload_bytes,
        "cloud_fallback_detected": report.cloud_fallback_detected,
        "violations": list(report.violations),
        "exit_status": 0 if report.verdict == "PASS" else 1,
        "honesty_note": (
            "the provider is an injected fake; this module cannot and does not exercise a "
            "real endpoint, so it proves the absence of an outbound call, not connectivity"
        ),
    }


__all__ = [
    "ALL_CODES",
    "AUTHORITY_ABSENT_CODE",
    "BundlerSpy",
    "CACHE_FRESH_CODE",
    "CACHE_MISS_CODE",
    "CACHE_STALE_CODE",
    "CACHED_LANES",
    "CLOUD_FALLBACK_VIOLATION",
    "CLOUD_LANES",
    "CachedSource",
    "CacheStore",
    "ColdStartReport",
    "ColdStartRequest",
    "GUARDED_SOCKET_ATTRIBUTES",
    "LANE_BY_NAME",
    "LANE_CODES",
    "LOCAL_LANE_SERVED_CODE",
    "LOCAL_LANES",
    "LaneOutcome",
    "LaneSpec",
    "NETWORK_DISABLED_CODE",
    "NetworkHardDisabled",
    "PERMITTED_PATH_SERVED_CODE",
    "REFUSAL_CODES",
    "OFFLINE_CAPABILITY",
    "OFFLINE_LANES",
    "PAYLOAD_LEAK_AFTER_REFUSAL",
    "OfflineColdStart",
    "OfflineContractViolation",
    "ProviderSpy",
    "SocketGuard",
    "assert_no_cloud_fallback",
    "assert_zero_provider_contact",
    "grade_cold_start",
    "hz041_gate",
    "install_socket_guard",
    "network_hard_disabled",
    "prove_guard_live",
    "run_offline_cold_start",
]
