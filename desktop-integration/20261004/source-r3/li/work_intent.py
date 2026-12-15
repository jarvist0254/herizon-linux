"""Recognize explicit work imperatives, not quoted examples or ordinary questions."""
from __future__ import annotations

import re


def parse_work_intent(text: str) -> dict | None:
    goal = re.fullmatch(r"\s*(?:please\s+)?set\s+(?:a\s+)?goal\s*:\s*(.+?)\s*", text, re.I | re.S)
    if goal:
        return {"kind": "goal", "objective": goal[1], "root": None, "needs_root": False}
    scan = re.fullmatch(r'\s*(?:please\s+)?scan\s+(?:the\s+)?(?:(?:whole|entire|complete)\s+)?(project|filesystem|file system|drive)(?:\s+(?:at|in)\s+(.+?))?\s*[.!]?\s*', text, re.I)
    if not scan: return None
    root = scan[2].strip().strip('"') if scan[2] else None
    return {"kind": "scan", "objective": text.strip(), "root": root,
            "needs_root": scan[1].lower() != "project" and root is None}
