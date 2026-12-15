"""Inbox adapter: not_connected until the owner authorizes a real account."""
from __future__ import annotations


class InboxNotConnected(RuntimeError):
    """No authorized inbox account is connected."""


class InboxAdapter:
    def status(self) -> dict[str, str]:
        return {
            "state": "not_connected",
            "reason": "No authorized inbox account is connected. Local operation does not require mail.",
        }

    def list_messages(self) -> list[dict]:
        raise InboxNotConnected(self.status()["reason"])
