"""Fail-closed authentication primitives for the loopback desktop gateway."""
from __future__ import annotations

import hmac
import fnmatch
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit


PUBLIC = "public"
BROWSER = "browser"
BEARER = "bearer"

# Every public gateway route is classified here. New API paths default to
# bearer-only, so adding a route cannot accidentally make it anonymous.
ROUTE_MATRIX: tuple[tuple[str, str, str], ...] = (
    ("GET", "/", PUBLIC),
    ("GET", "/v1/desktop/bootstrap", PUBLIC),
    ("GET", "/health", BROWSER),
    ("GET", "/v1/models", BROWSER),
    ("GET", "/v1/local-profiles", BROWSER),
    ("GET", "/v1/local-models", BROWSER),
    ("GET", "/v1/model-sets", BROWSER),
    ("POST", "/v1/model-sets/*/load", BROWSER),
    ("POST", "/v1/local-inference/stop", BROWSER),
    ("*", "/v1/attachments/*", BEARER),
    ("POST", "/v1/conversations/*/attachments", BEARER),
    ("*", "/v1/generations*", BEARER),
    ("*", "/v1/local-retrieval/*", BEARER),
    ("*", "/v1/discovery/*", BEARER),
    ("*", "/farm/*", BEARER),
    ("*", "/v1/conversations*", BROWSER),
    ("POST", "/v1/chat/completions", BROWSER),
    ("*", "/v1/projects*", BROWSER),
    ("*", "/v1/files/*", BROWSER),
    ("*", "/v1/rolling-context*", BROWSER),
)


def _route_matches(pattern: str, path: str) -> bool:
    return fnmatch.fnmatchcase(path, pattern)


def route_policy(method: str, path: str) -> str:
    """Return the reviewed policy; unknown API routes are bearer-only."""
    for expected_method, pattern, policy in ROUTE_MATRIX:
        if expected_method in {"*", method.upper()} and _route_matches(pattern, path):
            return policy
    return BEARER


def renderer_path(value: str) -> str:
    """Accept only a clean, query-free, same-origin renderer-relative path."""
    if not isinstance(value, str) or "\\" in value:
        raise ValueError("renderer path must be a same-origin path")
    parsed = urlsplit(value)
    decoded = unquote(parsed.path)
    if (parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or not decoded.startswith("/")
            or (decoded != "/" and any(part in {"", ".", ".."} for part in decoded.split("/")[1:]))):
        raise ValueError("renderer path must be a same-origin path")
    return decoded


class LocalAuth:
    """Read a supervisor-owned bearer and hold non-transferable browser sessions."""

    cookie_name = "gateway_session"

    def __init__(self, token_path: Path, *, session_ttl_seconds: int = 300):
        self.token_path = Path(token_path)
        self.session_ttl_seconds = session_ttl_seconds
        self._sessions: dict[str, float] = {}
        self._lock = threading.Lock()

    @staticmethod
    def loopback_host(host: str | None) -> bool:
        return bool(host and host.lower() in {"127.0.0.1:8077", "localhost:8077", "[::1]:8077"})

    @staticmethod
    def same_origin(origin: str | None, host: str) -> bool:
        if origin is None:
            return True
        parsed = urlsplit(origin)
        return (parsed.scheme == "http" and parsed.netloc.lower() == host.lower()
                and not parsed.path and not parsed.query and not parsed.fragment)

    def _token(self) -> str | None:
        try:
            token = self.token_path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        return token or None

    def bearer_matches(self, supplied: str | None) -> bool:
        expected = self._token()
        return bool(expected and supplied and hmac.compare_digest(expected, supplied))

    def issue_browser_session(self) -> tuple[str, int]:
        session = secrets.token_urlsafe(32)
        expires = time.monotonic() + self.session_ttl_seconds
        with self._lock:
            self._sessions[session] = expires
            self._sessions = {key: value for key, value in self._sessions.items() if value > time.monotonic()}
        return session, self.session_ttl_seconds

    def browser_session_matches(self, supplied: str | None) -> bool:
        if not supplied:
            return False
        with self._lock:
            expires = self._sessions.get(supplied, 0)
            if expires <= time.monotonic():
                self._sessions.pop(supplied, None)
                return False
            return True

    @staticmethod
    def bootstrap_payload() -> dict[str, object]:
        return {"ok": True, "capabilities": {
            "same_origin_browser_session": True,
            "streaming_generations": True,
            "durable_attachments": True,
        }}
