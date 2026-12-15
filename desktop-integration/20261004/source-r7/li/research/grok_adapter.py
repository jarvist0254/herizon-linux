"""Grok/xAI adapter — credential presence only; never call paid APIs (U13 / §10.2).

Locates the approved credential reference solely via explicit env var
``XAI_API_KEY`` presence. Reports length and a short redacted prefix only.
Does not dump the environment, does not print secrets, and does not call xAI.
"""
from __future__ import annotations

import os
from typing import Any

NOT_CHECKED = "NOT_CHECKED"
_ENV_NAME = "XAI_API_KEY"
_PREFIX_CHARS = 4  # short redacted prefix only (e.g. "xai-")


def _redacted_ref(value: str) -> dict[str, Any]:
    """Return length + short prefix; never the full secret."""
    prefix = value[:_PREFIX_CHARS] if value else ""
    # Cap reported prefix hard so long accidental values cannot leak.
    if len(prefix) > 8:
        prefix = prefix[:8]
    return {
        "env": _ENV_NAME,
        "length": len(value),
        "prefix": prefix,
        "redacted": True,
    }


class GrokAdapter:
    """Fail-closed xAI/Grok status adapter for Local Intelligence."""

    def __init__(self, *, env_name: str = _ENV_NAME) -> None:
        self._env_name = env_name

    def _read_key_presence(self) -> tuple[bool, str | None]:
        """Read only the named env var. Never iterate os.environ."""
        # Explicit single-key lookup — do not call os.environ.keys()/items().
        value = os.environ.get(self._env_name)
        if value is None or value == "":
            return False, None
        return True, value

    def authentication_status(self) -> dict[str, Any]:
        present, value = self._read_key_presence()
        if not present or value is None:
            return {
                "provider": "grok",
                "status": NOT_CHECKED,
                "credential_present": False,
                "credential_ref": {"env": self._env_name, "present": False},
                "invoked": False,
                "api_called": False,
                "quota": NOT_CHECKED,
                "usage": NOT_CHECKED,
                "billing": NOT_CHECKED,
                "note": (
                    "XAI_API_KEY absent. Grok subscription ownership is not proof of "
                    "funded API access. No API call performed."
                ),
            }
        return {
            "provider": "grok",
            "status": "present_unvalidated",
            "credential_present": True,
            "credential_ref": _redacted_ref(value),
            "invoked": False,
            "api_called": False,
            "quota": NOT_CHECKED,
            "usage": NOT_CHECKED,
            "billing": NOT_CHECKED,
            "note": (
                "Credential reference present via env; identity/billing not validated. "
                "No xAI API call performed (spend-safe foundation)."
            ),
        }

    def validate_identity(self) -> dict[str, Any]:
        """Report presence only — deliberately does not call xAI endpoints."""
        snap = self.authentication_status()
        return {
            "provider": "grok",
            "status": snap["status"],
            "credential_present": snap["credential_present"],
            "credential_ref": snap.get("credential_ref"),
            "invoked": False,
            "api_called": False,
            "model": NOT_CHECKED,
            "billing": NOT_CHECKED,
            "reason": (
                "Foundation adapter does not call paid xAI APIs; "
                "presence reported without network validation."
            ),
        }

    def request_adjudication(
        self,
        *,
        objective: str,
        evidence_refs: list[str] | tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Fail-closed: never invoke xAI from this foundation slice."""
        snap = self.authentication_status()
        return {
            "provider": "grok",
            "status": NOT_CHECKED if not snap["credential_present"] else "present_unvalidated",
            "objective": (objective or "")[:500],
            "evidence_refs": list(evidence_refs)[:32],
            "invoked": False,
            "completed": False,
            "api_called": False,
            "usage": NOT_CHECKED,
            "quota": NOT_CHECKED,
            "cost": NOT_CHECKED,
            "reason": "Grok API calls are not authorized in this foundation adapter.",
        }

    def health(self) -> dict[str, Any]:
        snap = self.authentication_status()
        return {
            "provider": "grok",
            "healthy": False,
            "status": snap["status"],
            "credential_present": snap["credential_present"],
            "api_called": False,
        }
