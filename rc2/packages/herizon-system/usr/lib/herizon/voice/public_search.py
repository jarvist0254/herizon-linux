"""One explicitly requested public web search using the Wiby JSON API."""

import ipaddress
import json
import re
from contextlib import closing
from html import unescape
from http.client import HTTPException, HTTPSConnection
from time import monotonic
from urllib.parse import urlencode, urlsplit


ATTRIBUTION = "Search results provided by Wiby (https://wiby.me/)"

_HOST = "wiby.me"
_SOCKET_TIMEOUT = 5
_RESPONSE_DEADLINE = 10
_MAX_RESPONSE_BYTES = 256 * 1024
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
_NUMERIC_DNS_LABEL = re.compile(r"(?:[0-9]+|0x[0-9a-f]*)", re.ASCII)
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")


class PublicSearchError(RuntimeError):
    """A user-readable search input or provider error."""


def _is_public_url(url: str) -> bool:
    if len(url) > 2048 or any(char.isspace() or ord(char) < 32 or char == "\x7f" for char in url):
        return False
    if "\\" in url:
        return False

    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return False

    if parsed.scheme not in {"https", "http"} or not hostname or port == 0:
        return False
    if parsed.username is not None or "%" in parsed.netloc:
        return False

    try:
        host = hostname.encode("idna").decode("ascii").rstrip(".").lower()
    except UnicodeError:
        return False

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        return (
            len(host) <= 253
            and len(labels) > 1
            and not host.endswith(_LOCAL_SUFFIXES)
            and not _NUMERIC_DNS_LABEL.fullmatch(labels[-1])
            and all(_DNS_LABEL.fullmatch(label) for label in labels)
        )

    return address.is_global and not address.is_multicast


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    normalized = " ".join(unescape(value).split())
    return "".join(char for char in normalized if char.isprintable())[:limit]


def _read_rows(query_string: str) -> list:
    deadline = monotonic() + _RESPONSE_DEADLINE
    headers = {"Accept": "application/json", "User-Agent": "LocalIntelligence/1.0"}
    try:
        with closing(HTTPSConnection(_HOST, timeout=_SOCKET_TIMEOUT)) as connection:
            connection.request("GET", f"/json/?{query_string}", headers=headers)
            with connection.getresponse() as response:
                if response.status != 200:
                    raise PublicSearchError(f"Wiby returned HTTP {response.status}.")
                body = bytearray()
                while True:
                    if monotonic() >= deadline:
                        raise PublicSearchError("The Wiby request timed out.")
                    chunk = response.read1(min(8192, _MAX_RESPONSE_BYTES + 1 - len(body)))
                    if not chunk:
                        break
                    body.extend(chunk)
                    if len(body) > _MAX_RESPONSE_BYTES:
                        raise PublicSearchError("The Wiby response was too large.")
    except TimeoutError:
        raise PublicSearchError("The Wiby request timed out.") from None
    except (OSError, HTTPException):
        raise PublicSearchError("Unable to reach Wiby.") from None

    try:
        rows = json.loads(body)
    except (ValueError, RecursionError):
        raise PublicSearchError("Wiby returned invalid search data.") from None
    if not isinstance(rows, list):
        raise PublicSearchError("Wiby returned invalid search data.")
    return rows


def search_public(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Send the supplied query once, then return up to five Wiby result links."""
    query = " ".join(query.split()) if isinstance(query, str) else ""
    if not 2 <= len(query) <= 300 or any(ord(char) < 32 for char in query):
        raise PublicSearchError("Enter a public search query of 2 to 300 characters.")
    if type(limit) is not int or not 1 <= limit <= 5:
        raise PublicSearchError("The search result limit must be between 1 and 5.")
    try:
        query_string = urlencode({"q": query})
    except UnicodeError:
        raise PublicSearchError("The search query contains invalid text.") from None

    results = []
    seen = set()
    for row in _read_rows(query_string):
        if not isinstance(row, dict):
            continue
        fields = {key.casefold(): value for key, value in row.items()}
        title = _text(fields.get("title"), 240)
        url = fields.get("url")
        if not title or not isinstance(url, str) or url in seen or not _is_public_url(url):
            continue
        snippet = _text(fields.get("snippet") or fields.get("description"), 500)
        results.append({"title": title, "url": url, "snippet": snippet})
        seen.add(url)
        if len(results) == limit:
            break
    return results
