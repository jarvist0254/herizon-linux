"""Metrics adapter refuses demonstration numbers when no account is connected."""
from __future__ import annotations


class MetricsUnavailable(RuntimeError):
    """Connected advertising/revenue source is absent."""


class MetricsAdapter:
    def status(self) -> dict[str, str]:
        return {
            "state": "not_connected",
            "reason": "No advertising or revenue source is connected. Unavailable, not zero.",
        }

    def snapshot(self) -> dict:
        raise MetricsUnavailable(self.status()["reason"])
