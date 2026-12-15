"""Persistent rolling context files and stage context compaction.

Enables rolling work globally in Local Intelligence without losing history
when context limits are reached during multi-stage recipes or extended turns.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Callable
import uuid


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _sanitize_id(identifier: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", str(identifier).strip())
    return cleaned[:80] if cleaned else f"session_{int(datetime.now(timezone.utc).timestamp())}"


class RollingContextSession:
    """Manages persistent on-disk rolling work transcripts and stage artifacts."""

    def __init__(self, session_id: str | None = None, root_dir: Path | None = None):
        if root_dir is None:
            from farm import config
            root_dir = config.ROOT / "state" / "rolling_context"
        self.root_dir = Path(root_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)

        if session_id and str(session_id).strip():
            self.session_id = _sanitize_id(session_id)
        else:
            ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            self.session_id = f"session_{ts}_{uuid.uuid4().hex[:8]}"

        self.session_dir = self.root_dir / self.session_id
        self.session_dir.mkdir(parents=True, exist_ok=True)

        self.session_file = self.session_dir / "rolling_work.md"
        self.summary_file = self.session_dir / "summary.md"
        self.manifest_file = self.session_dir / "manifest.json"

        self.global_latest_file = self.root_dir / "latest_rolling_work.md"
        self.global_summary_file = self.root_dir / "latest_summary.md"

        self.stage_records: list[dict] = []
        self.compacted_stages: list[int] = []
        self._initialized = False

    @property
    def rolling_file_name(self) -> str:
        return self.session_file.name

    def init_session(self, title: str, query: str, recipe_id: str = "",
                     roles: list[str] | None = None, models: list[str] | None = None) -> None:
        """Initialize or resume the rolling session on disk."""
        if self._initialized:
            return
        roles = roles or []
        models = models or []
        now_str = _now()
        header = (
            f"# Local Intelligence Rolling Work Log\n\n"
            f"- **Session ID:** `{self.session_id}`\n"
            f"- **Timestamp:** {now_str}\n"
            f"- **Recipe:** {recipe_id or 'direct'}\n"
            f"- **Team Roster:** {', '.join(roles) if roles else 'single-model'}\n"
            f"- **Loaded Models:** {', '.join(models) if models else 'default'}\n\n"
            f"## User Request\n\n"
            f"> {query.strip()}\n\n"
            f"---\n\n"
        )
        if not self.session_file.exists():
            self._write_atomic(self.session_file, header)
        else:
            with self.session_file.open("a", encoding="utf-8") as f:
                f.write(f"\n\n---\n\n## New Turn: {now_str}\n\n> {query.strip()}\n\n---\n\n")

        self._update_global_latest()

        if not self.summary_file.exists():
            initial_summary = (
                f"# Rolling Work Summary - Session `{self.session_id}`\n\n"
                f"- **Goal:** {query.strip()[:200]}\n"
                f"- **Started:** {now_str}\n\n"
                f"### Completed Stages:\n"
            )
            self._write_atomic(self.summary_file, initial_summary)

        manifest = {
            "session_id": self.session_id,
            "created_at": now_str,
            "recipe_id": recipe_id,
            "roles": roles,
            "models": models,
            "stages_completed": 0,
        }
        self._write_atomic(self.manifest_file, json.dumps(manifest, indent=2))
        self._initialized = True

    def record_stage(self, index: int, stage_num: int, total_stages: int,
                     role: str, speaker: str, model: str, content: str) -> Path:
        """Persist a completed stage output to its own file and the rolling transcript."""
        now_str = _now()
        stage_filename = f"stage_{stage_num:02d}_{_sanitize_id(role)}.md"
        stage_file = self.session_dir / stage_filename

        stage_content = (
            f"# Stage {stage_num}/{total_stages}: {speaker} ({role})\n"
            f"- **Model:** `{model}`\n"
            f"- **Timestamp:** {now_str}\n\n"
            f"{content.strip()}\n"
        )
        self._write_atomic(stage_file, stage_content)

        rolling_append = (
            f"## Stage {stage_num}/{total_stages}: {speaker} ({role})\n"
            f"*{model} | {now_str}*\n\n"
            f"{content.strip()}\n\n"
            f"---\n\n"
        )
        with self.session_file.open("a", encoding="utf-8") as f:
            f.write(rolling_append)

        self._update_global_latest()

        summary_bullet = f"- **Stage {stage_num} ({speaker} / {role})**: {extract_stage_summary(role, speaker, model, content, 200)}\n"
        with self.summary_file.open("a", encoding="utf-8") as f:
            f.write(summary_bullet)
        self._write_atomic(self.global_summary_file, self.summary_file.read_text(encoding="utf-8"))

        record = {
            "index": index,
            "stage_num": stage_num,
            "total_stages": total_stages,
            "role": role,
            "speaker": speaker,
            "model": model,
            "content": content,
            "stage_file": str(stage_file),
            "timestamp": now_str,
        }
        self.stage_records.append(record)

        try:
            if self.manifest_file.exists():
                manifest = json.loads(self.manifest_file.read_text(encoding="utf-8"))
                manifest["stages_completed"] = len(self.stage_records)
                manifest["last_stage"] = {"stage_num": stage_num, "role": role, "model": model}
                self._write_atomic(self.manifest_file, json.dumps(manifest, indent=2))
        except Exception:
            pass

        return stage_file

    def _write_atomic(self, target: Path, content: str) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + f".tmp.{os.getpid()}_{uuid.uuid4().hex[:6]}")
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(target)

    def _update_global_latest(self) -> None:
        try:
            if self.session_file.exists():
                self._write_atomic(self.global_latest_file, self.session_file.read_text(encoding="utf-8"))
        except Exception:
            pass


def extract_stage_summary(role: str, speaker: str, model: str, content: str, max_chars: int = 350) -> str:
    """Extract a concise executive summary for a completed stage."""
    if not isinstance(content, str) or not content.strip():
        return "No content produced."
    text = content.strip()

    board_match = re.search(r"(?:^|\n)(?:BOARD|ASSIGNMENTS?|TASKS?):?\s*\n?(.*?)(?=\n\s*\n\s*[A-Z]|\Z)", text, re.I | re.S)
    if board_match and role in {"manager", "lead"}:
        board_lines = [line.strip() for line in board_match.group(1).splitlines() if line.strip()]
        if board_lines:
            return "Board: " + "; ".join(board_lines[:4])

    first_para = next((p.strip() for p in text.split("\n\n") if p.strip()), "")
    no_fence = re.sub(r"```[\s\S]*?```", "[code block omitted]", first_para).strip()
    norm = re.sub(r"\s+", " ", no_fence)
    if len(norm) > max_chars:
        norm = norm[:max_chars - 3].rstrip() + "..."
    return norm or "Completed stage deliverables."


def _compact_code_blocks(text: str, max_lines_per_block: int = 30, session_path: str = "") -> str:
    """Excerpts very long code blocks while retaining interfaces and context."""
    def replacer(match: re.Match) -> str:
        full_block = match.group(0)
        lines = full_block.splitlines()
        if len(lines) <= max_lines_per_block + 10:
            return full_block
        fence_open = lines[0]
        fence_close = lines[-1]
        head = lines[1:20]
        tail = lines[-10:-1]
        omitted = len(lines) - 2 - len(head) - len(tail)
        note = f"    // ... [{omitted} lines compacted for model context. Complete source in {session_path}] ..."
        return "\n".join([fence_open, *head, note, *tail, fence_close])
    return re.sub(r"```[a-zA-Z0-9_-]*\n[\s\S]*?```", replacer, text)


def compact_team_context(
    stage_records: list[dict],
    current_index: int,
    current_role: str,
    current_speaker: str,
    target_budget: int,
    count_fn: Callable[[str], int],
    session: RollingContextSession,
) -> tuple[str, bool, int]:
    """Compacts multi-stage team history to fit within target_budget.

    Returns:
        (compacted_text, was_compacted, tokens_saved)
    """
    if not stage_records:
        return "", False, 0

    full_pieces = [f"{r['speaker']}:\n{r['content']}" for r in stage_records]
    full_text = "\n\n".join(full_pieces)
    initial_tokens = count_fn(full_text)

    if initial_tokens <= target_budget:
        return full_text, False, 0

    session_ref = str(session.session_file)

    manager_rec = next((r for r in stage_records if r.get("role") in {"manager", "lead"}), None)
    predecessor_rec = stage_records[-1]

    # Tier 1: Keep manager assignments + intermediate stage summaries + full predecessor
    intermediate_recs = [r for r in stage_records if r is not manager_rec and r is not predecessor_rec]

    def build_tier1(pred_content: str, mgr_content: str) -> str:
        parts = [
            f"[Rolling work archive persisted to: {session_ref}]",
            "### Prior Team Stages (Compacted to fit context budget):",
        ]
        if manager_rec is not None:
            mgr_summary = extract_stage_summary(manager_rec["role"], manager_rec["speaker"], manager_rec["model"], mgr_content, 350)
            parts.append(f"- **{manager_rec['speaker']} (Manager)**: {mgr_summary}")

        for r in intermediate_recs:
            r_summary = extract_stage_summary(r["role"], r["speaker"], r["model"], r["content"], 220)
            parts.append(f"- **{r['speaker']} ({r['role']})**: {r_summary} [full output in rolling_work.md]")

        if predecessor_rec is not manager_rec:
            parts.append(
                f"\n### Immediate Handoff Artifact - Stage {predecessor_rec['stage_num']} "
                f"({predecessor_rec['speaker']} / {predecessor_rec['role']}):\n{pred_content.strip()}"
            )
        return "\n\n".join(parts)

    candidate = build_tier1(predecessor_rec["content"], manager_rec["content"] if manager_rec else "")
    tokens = count_fn(candidate)
    if tokens <= target_budget:
        session.compacted_stages.append(current_index)
        return candidate, True, initial_tokens - tokens

    # Tier 2: Compact large code blocks or verbose text in predecessor
    compacted_pred = _compact_code_blocks(predecessor_rec["content"], max_lines_per_block=25, session_path=session_ref)
    candidate = build_tier1(compacted_pred, manager_rec["content"] if manager_rec else "")
    tokens = count_fn(candidate)
    if tokens <= target_budget:
        session.compacted_stages.append(current_index)
        return candidate, True, initial_tokens - tokens

    # Tier 3: Aggressive compaction of predecessor and manager
    mgr_core = extract_stage_summary(manager_rec["role"], manager_rec["speaker"], manager_rec["model"], manager_rec["content"], 180) if manager_rec else ""
    lines = compacted_pred.splitlines()
    if len(lines) > 40:
        head = lines[:25]
        tail = lines[-12:]
        compacted_pred = "\n".join([
            *head,
            f"\n// ... [Middle details compacted ({len(lines) - 37} lines). Full unabridged code in {session_ref}] ...\n",
            *tail,
        ])

    candidate = build_tier1(compacted_pred, mgr_core)
    tokens = count_fn(candidate)
    if tokens <= target_budget:
        session.compacted_stages.append(current_index)
        return candidate, True, initial_tokens - tokens

    # Tier 4: Strict token-bounded truncation
    header_part = (
        f"[Rolling work archive: {session_ref}]\n"
        f"### Prior Team Work (Strict Compact Mode - Budget {target_budget}):\n"
    )
    if manager_rec is not None:
        header_part += f"- **Manager Goal:** {mgr_core[:150]}\n"
    for r in intermediate_recs:
        header_part += f"- **{r['speaker']} ({r['role']})**: Completed [see archive]\n"
    header_part += f"\n### Immediate Handoff ({predecessor_rec['speaker']}):\n"

    header_cost = count_fn(header_part)
    remaining_budget = max(64, target_budget - header_cost - 32)

    pred_raw = predecessor_rec["content"]
    approx_chars = remaining_budget * 2
    if len(pred_raw) > approx_chars:
        clipped_pred = pred_raw[:approx_chars] + f"\n\n[... Truncated for context budget; full transcript saved in {session_ref} ...]"
    else:
        clipped_pred = pred_raw

    candidate = header_part + clipped_pred
    tokens = count_fn(candidate)
    session.compacted_stages.append(current_index)
    return candidate, True, max(0, initial_tokens - tokens)


def get_latest_rolling_work_path(root_dir: Path | None = None) -> Path | None:
    """Return the Path to latest_rolling_work.md if it exists."""
    if root_dir is None:
        from farm import config
        root_dir = config.ROOT / "state" / "rolling_context"
    p = Path(root_dir) / "latest_rolling_work.md"
    return p if p.exists() else None


def read_latest_rolling_work(root_dir: Path | None = None, max_chars: int | None = None) -> str | None:
    """Read the latest rolling work transcript from disk."""
    p = get_latest_rolling_work_path(root_dir)
    if not p:
        return None
    try:
        content = p.read_text(encoding="utf-8")
        if max_chars is not None and len(content) > max_chars:
            return content[:max_chars]
        return content
    except OSError:
        return None


def list_rolling_sessions(root_dir: Path | None = None, limit: int = 20) -> list[dict]:
    """List recent rolling sessions on disk."""
    if root_dir is None:
        from farm import config
        root_dir = config.ROOT / "state" / "rolling_context"
    root = Path(root_dir)
    if not root.exists():
        return []
    results = []
    for item in sorted(root.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True):
        if item.is_dir():
            manifest = item / "manifest.json"
            work_file = item / "rolling_work.md"
            if work_file.exists():
                data = {"session_id": item.name, "path": str(work_file), "modified": item.stat().st_mtime}
                if manifest.exists():
                    try:
                        data.update(json.loads(manifest.read_text(encoding="utf-8")))
                    except Exception:
                        pass
                results.append(data)
                if len(results) >= limit:
                    break
    return results
