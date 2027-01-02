"""Gemini frontier adapter — AGY-preferred; Gemini CLI is forbidden (U12 / §10.1).

This foundation adapter reports authentication/route status without printing
secrets and never invokes Gemini CLI. Default status is NOT_CHECKED until an
authorized AGY envelope is supplied. Actual paid/provider dispatch remains
outside this module (Factory/AGY envelope path).
"""
from __future__ import annotations

import os
from typing import Any, Mapping, Sequence

NOT_CHECKED = "NOT_CHECKED"
GEMINI_PREFERRED_ROUTE = "AGY"
GEMINI_CLI_FORBIDDEN = True
_ACCOUNT_HINT = os.environ.get("HERIZON_GEMINI_ACCOUNT_HINT", "").strip()


class GeminiAdapter:
    """Fail-closed Gemini route descriptor for Local Intelligence research/escalation."""

    def __init__(self) -> None:
        self._last_envelope_id: str | None = None

    def authentication_status(self) -> dict[str, Any]:
        """Report auth/route posture. Never reads or prints credential material."""
        return {
            "provider": "gemini",
            "status": NOT_CHECKED,
            "preferred_route": GEMINI_PREFERRED_ROUTE,
            "gemini_cli": "forbidden",
            "api_key_required": "NOT_CHECKED",  # subscription AGY route may not need API key
            "account_hint": _ACCOUNT_HINT,
            "invoked": False,
            "quota": NOT_CHECKED,
            "usage": NOT_CHECKED,
            "note": (
                "AGY is the preferred Gemini route. Gemini CLI is forbidden for this MVP. "
                "Status remains NOT_CHECKED until an authorized AGY envelope is used."
            ),
        }

    def request_adjudication(
        self,
        *,
        objective: str,
        evidence_refs: Sequence[str] = (),
        authorized_agy_envelope: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Request frontier adjudication. Fail-closed without an AGY envelope.

        Even with an authorized envelope marker, this foundation slice does not
        dispatch to AGY or call any paid API — it only acknowledges the contract.
        """
        base = {
            "provider": "gemini",
            "preferred_route": GEMINI_PREFERRED_ROUTE,
            "gemini_cli": "forbidden",
            "objective": (objective or "")[:500],
            "evidence_refs": list(evidence_refs)[:32],
            "invoked": False,
            "completed": False,
            "api_called": False,
            "usage": NOT_CHECKED,
            "quota": NOT_CHECKED,
            "cost": NOT_CHECKED,
        }
        if not authorized_agy_envelope:
            return {
                **base,
                "status": NOT_CHECKED,
                "reason": "No authorized AGY envelope; Gemini CLI forbidden; fail-closed.",
            }

        route = str(authorized_agy_envelope.get("route") or "").upper()
        authorized = bool(authorized_agy_envelope.get("authorized"))
        task_id = authorized_agy_envelope.get("task_id")
        if route != "AGY" or not authorized:
            return {
                **base,
                "status": NOT_CHECKED,
                "reason": "Envelope missing AGY route authorization; fail-closed.",
            }

        self._last_envelope_id = str(task_id) if task_id else None
        return {
            **base,
            "status": "envelope_accepted_pending_dispatch",
            "reason": (
                "Authorized AGY envelope acknowledged; dispatch not performed in "
                "this foundation adapter (no CLI, no direct Gemini API call)."
            ),
            "task_id": self._last_envelope_id,
            "model_request": authorized_agy_envelope.get("model_request") or NOT_CHECKED,
            "invoked": False,
            "completed": False,
        }

    def health(self) -> dict[str, Any]:
        snap = self.authentication_status()
        return {
            "provider": "gemini",
            "healthy": False,
            "status": snap["status"],
            "preferred_route": GEMINI_PREFERRED_ROUTE,
            "gemini_cli": "forbidden",
        }
