"""Root-only Herizon owner settings helper: one fixed typed policy change, nothing else.

This program is the only way an owner policy change reaches the native search
core. polkit decides *whether* a human authorized it (``pkexec`` refuses without
an interactive admin authentication); this helper decides *what* may be applied,
and it accepts exactly one shape: a bounded JSON document on stdin with the
fields of ``herizon-core-owner-change-v1``. There is no argument, no shell, no
command name, no path and no free text that can be lifted from a conversation,
and no code path that can widen authority without an explicit owner release.

Every value that leaves this process goes to the core as a typed ``policy.set``
argument, and the reply is one JSON line so the calling settings UI can render a
receipt instead of guessing.

The owner endpoint is opened by the compiled bridge that pkexec runs, not here.
``OwnerChannelAuthorizer`` matches the kernel peer of the connection with the
process image at ``/usr/lib/herizon/herizon-core-settings-helper``, and a process
started as ``python3 <this file>`` has the interpreter as its recorded image, so
this module reaches the owner endpoint through the one already-connected
descriptor the bridge hands it. That descriptor and the single environment entry
naming it are transport: they select nothing and are never read as identity, and
without them this helper does what it did before, which is to dial the fixed owner
path itself -- a connection the core refuses, because the peer it records is this
interpreter rather than the helper.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import sys

# The compiled bridge execs this file with ``python3 -I``, so no wrapper adds the
# cohort import directories any more. Both are literals of this file, appended
# under the interpreter's own path so nothing here can shadow a standard-library
# module, and neither one is taken from an argument or the environment: what the
# bridge hands over is a descriptor, never a path.
RUNTIME_COHORT_PATHS = ("/opt/herizon", "/usr/lib/herizon")


def _use_runtime_cohort_paths() -> None:
    for cohort_path in RUNTIME_COHORT_PATHS:
        if cohort_path not in sys.path:
            sys.path.append(cohort_path)


_use_runtime_cohort_paths()

from li import os_core_policy as policy
from li.os_core_client import CoreClient, CoreError, OwnerSettingsClient
from li.os_core_settings import (
    MAX_POLICY_DOCUMENT_BYTES,
    POLKIT_SETTINGS_ACTION,
    OwnerScope,
    SettingsError,
    parse_owner_change_document,
)

HELPER_NAME = "herizon-core-settings-helper"
#: The owner endpoint. It is the only channel the core accepts ``policy.set``,
#: ``index.pause`` or ``index.resume`` on, and a nonroot process cannot connect to
#: it: the kernel peer identity, not a field in the document, opens that door.
HELPER_SOCKET_PATH = policy.DEFAULT_OWNER_SOCKET_PATH
#: The retrieval endpoint, used here for one thing only -- reading the live scope
#: back. ``policy.status`` is a read action and is deliberately not part of the
#: owner endpoint's three-action table.
READ_SOCKET_PATH = policy.DEFAULT_SOCKET_PATH
#: The one environment entry the native bridge is allowed to name, and the one
#: descriptor it names. The value is a fixed number, not a path, a module or a
#: socket address: it says which already-connected descriptor to use, nothing
#: else, and the core authorizes the peer that opened it.
OWNER_HELPER_FD_ENV = "HERIZON_OWNER_HELPER_FD"
OWNER_HELPER_FD = 3
# A scope change can commit before the index finishes invalidating old rows.
# Only the owner mutation exchange gets this longer deadline.
OWNER_CHANGE_TIMEOUT_SECONDS = 60.0
EXIT_REFUSED = 1
EXIT_NOT_ROOT = 2


def bridge_descriptor():
    """The descriptor the native bridge handed over, or ``None`` when there is none.

    The handoff is accepted under exactly one shape -- the fixed entry naming the
    fixed descriptor, which really is a socket -- and any other value is a refusal.
    Nothing here can be talked into opening an owner channel of its own: an
    interpreter that connected by itself is a peer the core does not recognize.
    """
    marker = os.environ.get(OWNER_HELPER_FD_ENV)
    if marker is None:
        return None
    if marker != str(OWNER_HELPER_FD):
        raise SettingsError("owner_channel_unavailable",
                            "the native owner bridge named a descriptor this helper does not use")
    try:
        handed_mode = os.fstat(OWNER_HELPER_FD).st_mode
    except OSError as missing:
        raise SettingsError("owner_channel_unavailable",
                            "the native owner bridge handed no descriptor") from missing
    if not stat.S_ISSOCK(handed_mode):
        raise SettingsError("owner_channel_unavailable",
                            "the descriptor handed over by the native owner bridge is not a socket")
    return OWNER_HELPER_FD


class BridgeOwnerClient(OwnerSettingsClient):
    """The owner endpoint over the descriptor the native bridge already connected.

    Every rule above the transport stays the pinned ``OwnerSettingsClient``: the
    three-action table, the field names, the request envelope, the size bound and
    the reply check. Only ``_connect`` differs, and it opens nothing -- it
    duplicates the one descriptor the bridge handed over, so this process cannot
    manufacture a peer identity for itself.
    """

    def __init__(self, connection_fd: int):
        super().__init__(HELPER_SOCKET_PATH, timeout=OWNER_CHANGE_TIMEOUT_SECONDS)
        self.connection_fd = int(connection_fd)

    def _connect(self):
        try:
            connection = socket.fromfd(self.connection_fd, socket.AF_UNIX, socket.SOCK_STREAM)
        except OSError as unusable:
            raise CoreError(
                "service_unreachable",
                f"the native owner bridge handed no usable connection: {unusable.strerror}"
            ) from unusable
        connection.settimeout(self.timeout)
        return connection


class OwnerChangeChannel:
    """Read the current scope on the retrieval endpoint, change it on the owner one.

    The helper never takes a socket, a command or a file from the document; both
    paths are literals of this file. The owner connection is the one the native
    bridge opened; the read endpoint stays an ordinary retrieval client.
    """

    def __init__(self, *, status_client=None, owner_client=None):
        self.status_client = status_client if status_client is not None else CoreClient(READ_SOCKET_PATH)
        if owner_client is not None:
            self.owner_client = owner_client
        else:
            descriptor = bridge_descriptor()
            self.owner_client = (
                BridgeOwnerClient(descriptor) if descriptor is not None
                else OwnerSettingsClient(HELPER_SOCKET_PATH, timeout=OWNER_CHANGE_TIMEOUT_SECONDS)
            )

    def policy_status(self):
        return self.status_client.policy_status()

    def policy_set(self, **arguments):
        return self.owner_client.policy_set(**arguments)

    def index_pause(self):
        return self.owner_client.index_pause()

    def index_resume(self):
        return self.owner_client.index_resume()


def _verdict(granted: bool, code: str, message: str, **extra) -> dict:
    payload = {"granted": bool(granted), "code": code, "message": message,
               "action_id": POLKIT_SETTINGS_ACTION}
    payload.update(extra)
    return payload


def read_document(stream) -> str:
    """One bounded stdin read. An oversized or absent document is a refusal."""
    raw = stream.read(MAX_POLICY_DOCUMENT_BYTES + 1)
    if raw is None:
        raise SettingsError("missing_document", "no policy change document was supplied")
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if len(raw) > MAX_POLICY_DOCUMENT_BYTES:
        raise SettingsError("document_too_large", "the policy change document exceeds the bound")
    if not raw.strip():
        raise SettingsError("missing_document", "no policy change document was supplied")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as refused:
        raise SettingsError("invalid_policy_document", "the document is not UTF-8") from refused


def _document_stream():
    """The caller's stdin, read as bytes when the interpreter exposes them.

    The native bridge hands this process the pkexec pipe directly, so the bound is
    counted in bytes and a document that is not UTF-8 stays the typed refusal
    ``read_document`` already defines instead of turning into an error on the way
    in. A caller that supplies its own text stream is unaffected.
    """
    buffer = getattr(sys.stdin, "buffer", None)
    return buffer if buffer is not None else sys.stdin


def apply_change(text: str, *, client=None, print_policy=None) -> dict:
    """Validate against the *live* policy, then issue one typed action.

    ``expected_generation`` is checked against the generation the service reports
    right now, so a document prepared before an owner changed the scope cannot be
    replayed against the new one.
    """
    change, _canonical = parse_owner_change_document(text)
    core = client if client is not None else OwnerChangeChannel()
    try:
        status = core.policy_status()
    except CoreError as unreachable:
        return _verdict(False, "core_unreachable",
                        f"the native search core did not answer: {unreachable.message}")
    scope = OwnerScope.from_status(status)
    try:
        arguments = change.validate(scope)
    except SettingsError as refusal:
        return _verdict(False, refusal.code, refusal.message)
    try:
        result = core.policy_set(**arguments)
    except CoreError as refusal:
        if refusal.code == "request_timeout":
            return _verdict(False, refusal.code,
                            "The owner change could not be confirmed in time. "
                            "Review the current scope before trying again.")
        return _verdict(False, refusal.code, refusal.message)
    after = policy_document(result)
    if print_policy is not None:
        print_policy(after)
    return _verdict(True, "granted", "the owner policy was changed and is now in force",
                    generation_after=after.get("generation"),
                    mode=after.get("mode"),
                    roots=list(after.get("roots") or []),
                    exclusions=list(after.get("exclusions") or []),
                    indexing_paused=bool(after.get("indexing_paused", False)),
                    changed=sorted(key for key in arguments if key != "expected_generation"))


def policy_document(status) -> dict:
    """The ``policy`` sub-document of a policy.status/policy.set reply."""
    if not isinstance(status, dict):
        raise SettingsError("invalid_policy_status", "the core did not answer with a policy document")
    payload = status.get("policy")
    if not isinstance(payload, dict):
        payload = status
    if payload.get("mode") not in (policy.POLICY_MODE_FULL, policy.POLICY_MODE_RESTRICTED):
        raise SettingsError("invalid_policy_status", "the core reported an unusable policy mode")
    return payload


def main(argv=None, *, stdin_stream=None, client=None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments:
        # The document travels on stdin only. A helper that accepted words could
        # be talked into running something, so one argument is a misuse to refuse.
        _emit(_verdict(False, "unexpected_argument", "this helper accepts no command-line argument"))
        return EXIT_REFUSED
    if getattr(os, "geteuid", lambda: 0)() != policy.ROOT_UID:
        _emit(_verdict(False, "privileged_mode_required",
                        "the owner settings helper must run as root through the authorized policy agent"))
        return EXIT_NOT_ROOT
    stream = stdin_stream if stdin_stream is not None else _document_stream()
    try:
        text = read_document(stream)
    except SettingsError as refusal:
        _emit(_verdict(False, refusal.code, refusal.message))
        return EXIT_REFUSED
    try:
        verdict = apply_change(text, client=client)
    except SettingsError as refusal:
        _emit(_verdict(False, refusal.code, refusal.message))
        return EXIT_REFUSED
    _emit(verdict)
    return 0 if verdict["granted"] else EXIT_REFUSED


def _emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, sort_keys=True) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
