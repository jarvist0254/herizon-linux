"""Authenticated terminal access to the shared Local Intelligence work engine."""
from __future__ import annotations


async def request(method: str, path: str, body: dict | None = None):
    import httpx
    from li.power import gateway_authorization_header
    headers = gateway_authorization_header()
    if not headers.get("Authorization"):
        raise RuntimeError("Local gateway credential unavailable; start the Local Intelligence gateway")
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5)) as client:
        response = await client.request(method, "http://127.0.0.1:8077" + path, json=body, headers=headers)
        if response.is_error:
            detail = response.json().get("detail", response.reason_phrase)
            raise RuntimeError(f"Gateway {response.status_code}: {detail}")
        return response.json()


def describe(goal: dict) -> str:
    if goal.get("kind") == "authorized_task":
        project = goal.get("project") if isinstance(goal.get("project"), dict) else {}
        phase, route = goal.get("phase", goal.get("state", "NOT_CHECKED")), goal.get("route", "NOT_CHECKED")
        names = {"qwen": "Qwen", "gemini": "Gemini", "local": "Local Intelligence", "factory": "Factory"}
        lines = [f"**{goal.get('objective', 'Authorized task')}**", "", f"`{goal.get('id', 'NOT_CHECKED')}` · {phase}", "", f"Project: {project.get('name', 'Registered project')}", "", f"Route: {names.get(route, 'NOT_CHECKED')} · {goal.get('access_mode', 'NOT_CHECKED')}", "", f"Why: {goal.get('route_reason', 'NOT_CHECKED')}"]
        if phase == "operator_required": lines.extend(("", "Operator action required; the provider was not invoked by Local Intelligence."))
        for artifact in goal.get("artifacts", ()):
            if isinstance(artifact, dict) and isinstance(artifact.get("path"), str): lines.extend(("", f"Artifact: {artifact['path']} · {artifact.get('status', 'NOT_CHECKED')}"))
        for check in goal.get("checks", ()):
            if isinstance(check, dict) and isinstance(check.get("kind"), str): lines.extend(("", f"Check: {check['kind']} · {check.get('outcome', 'NOT_CHECKED')}"))
        return "\n".join(lines)
    counts = goal.get("progress", {})
    return (f"**{goal.get('objective', 'Goal')}**\n\n"
            f"`{goal['id']}` · {goal['state']}\n\n"
            f"Root: `{goal.get('root', '')}`\n\n"
            f"Files found: {counts.get('files_seen', 0)} · read: {counts.get('files_read', 0)} · "
            f"skipped: {counts.get('skipped', 0)} · unreadable: {counts.get('unreadable', 0)}\n\n"
            f"{goal.get('summary') or ''}" + (f"\n\nError: {goal['error']}" if goal.get('error') else ""))
