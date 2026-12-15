"""Cooperative, restartable full-root inventory. Never executes model-written code."""
from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import stat

from li.work_store import WorkStore
from li.qrag_client import _SECRET_PATH, _SENSITIVE_VALUE

TEXT_LIMIT = 1_000_000


class WorkEngine:
    def __init__(self, store: WorkStore, task_coordinator=None):
        self.store = store
        self.task_coordinator = task_coordinator
        self.tasks: dict[str, asyncio.Task] = {}

    def _authorized_task(self, job_id: str) -> bool:
        try:
            self.store.get_task(job_id)
        except KeyError:
            return False
        return True

    async def resume(self, job_id: str):
        if self.task_coordinator is not None and self._authorized_task(job_id):
            return await self.task_coordinator.resume(job_id)
        task = self.tasks.get(job_id)
        if task is not None and not task.done():
            return self.store.get(job_id)
        self.store.transition(
            job_id,
            "running",
            summary="Scanning explicit root; progress is a live count, not a final total",
        )
        self.tasks[job_id] = asyncio.create_task(self._run(job_id))
        return self.store.get(job_id)

    async def wait(self, job_id: str):
        if self.task_coordinator is not None and self._authorized_task(job_id):
            return await self.task_coordinator.wait(job_id)
        task = self.tasks.get(job_id)
        if task is not None:
            await asyncio.shield(task)

    async def pause(self, job_id: str):
        if self.task_coordinator is not None and self._authorized_task(job_id):
            return await self.task_coordinator.pause(job_id)
        self.store.transition(job_id, "paused")
        await self.wait(job_id)
        return self.store.get(job_id)

    async def import_contribution(self, job_id: str, **kwargs):
        if self.task_coordinator is None or not self._authorized_task(job_id):
            raise ValueError("contribution import requires an operator-required task")
        return await self.task_coordinator.import_contribution(job_id, **kwargs)

    async def cancel(self, job_id: str):
        if self.task_coordinator is not None and self._authorized_task(job_id):
            return await self.task_coordinator.cancel(job_id)
        self.store.transition(
            job_id, "cancelled", summary="Cancelled; partial inventory retained"
        )
        await self.wait(job_id)
        return self.store.get(job_id)

    async def _run(self, job_id: str):
        try:
            while self.store.state(job_id) == "running":
                pending = await asyncio.to_thread(self.step, job_id)
                if not pending:
                    goal = self.store.get(job_id)
                    if goal["state"] != "running":
                        return
                    counts = goal["progress"]
                    summary = (
                        f"Inventory finished: {counts['files_seen']} files, {counts['directories']} directories; "
                        f"{counts['files_read']} text files verified; {counts['skipped']} skipped, "
                        f"{counts['unreadable']} unreadable. No files changed. "
                        "Enumeration has no depth or file-count cap. This is not a complete semantic audit; "
                        "binary, secret and text files over 1 MB are not read."
                    )
                    state = "completed"
                    if goal["kind"] == "goal":
                        state = "paused"
                        summary += " Objective not achieved by inventory alone; analysis and verification remain."
                    self.store.transition(job_id, state, summary=summary)
                    return
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            if self.store.state(job_id) == "running":
                self.store.transition(job_id, "paused")
            raise
        except Exception as exc:
            self.store.transition(
                job_id, "failed", error=f"{type(exc).__name__}: {exc}"[:500]
            )

    def step(self, job_id: str, batch_size: int = 32) -> bool:
        goal = self.store.get(job_id, include_progress=False)
        root = Path(goal["root"])
        entries = self.store.pending(job_id, batch_size)
        for entry in entries:
            if self.store.state(job_id) != "running":
                return True
            relative = entry["path"]
            path = root / relative
            try:
                info = path.lstat()
                if (
                    stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & 0x400
                ):
                    self.store.finish_entry(
                        job_id,
                        relative,
                        "skipped",
                        reason="Link or reparse point; not followed",
                    )
                    continue
                if not path.resolve().is_relative_to(root):
                    self.store.finish_entry(
                        job_id, relative, "skipped", reason="Outside explicit root"
                    )
                    continue
                if _SECRET_PATH.search(relative) or path.name in {
                    "System Volume Information",
                    "$RECYCLE.BIN",
                }:
                    self.store.finish_entry(
                        job_id,
                        relative,
                        "skipped",
                        reason="Sensitive or system path; content not read",
                    )
                    continue
                if stat.S_ISDIR(info.st_mode):
                    discovered = []
                    with os.scandir(path) as children:
                        for child in children:
                            if self.store.state(job_id) != "running":
                                self.store.add_many(job_id, discovered)
                                return True
                            kind = (
                                "directory"
                                if child.is_dir(follow_symlinks=False)
                                else "file"
                            )
                            discovered.append(
                                (str(Path(child.path).relative_to(root)), kind)
                            )
                            if len(discovered) >= 256:
                                self.store.add_many(job_id, discovered)
                                discovered = []
                    if discovered:
                        self.store.add_many(job_id, discovered)
                    self.store.finish_entry(job_id, relative, "enumerated")
                elif stat.S_ISREG(info.st_mode):
                    if info.st_size > TEXT_LIMIT:
                        self.store.finish_entry(
                            job_id,
                            relative,
                            "skipped",
                            bytes=info.st_size,
                            reason="Content over 1 MB; inventoried only",
                        )
                        continue
                    # Verify identity on the opened handle and after the read.
                    descriptor = os.open(
                        path,
                        os.O_RDONLY
                        | getattr(os, "O_NOFOLLOW", 0)
                        | getattr(os, "O_NONBLOCK", 0),
                    )
                    with os.fdopen(descriptor, "rb") as stream:
                        before = os.fstat(stream.fileno())
                        if not stat.S_ISREG(before.st_mode) or (
                            before.st_dev,
                            before.st_ino,
                            before.st_size,
                            before.st_mtime_ns,
                        ) != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns):
                            raise OSError("File identity changed during scan")
                        content = stream.read(TEXT_LIMIT + 1)
                        after = os.fstat(stream.fileno())
                    if len(content) > TEXT_LIMIT or (
                        before.st_size,
                        before.st_mtime_ns,
                    ) != (after.st_size, after.st_mtime_ns):
                        raise OSError("File changed during scan")
                    if b"\0" in content:
                        self.store.finish_entry(
                            job_id,
                            relative,
                            "skipped",
                            bytes=info.st_size,
                            reason="Binary content; inventoried only",
                        )
                        continue
                    try:
                        decoded = content.decode("utf-8")
                    except UnicodeDecodeError:
                        self.store.finish_entry(
                            job_id,
                            relative,
                            "skipped",
                            bytes=info.st_size,
                            reason="Non UTF-8 content; inventoried only",
                        )
                        continue
                    excerpt = _SENSITIVE_VALUE.sub("[redacted]", decoded)[:2000]
                    self.store.finish_entry(
                        job_id,
                        relative,
                        "read",
                        bytes=len(content),
                        sha256=hashlib.sha256(content).hexdigest(),
                        excerpt=excerpt,
                        mtime_ns=after.st_mtime_ns,
                    )
                else:
                    self.store.finish_entry(
                        job_id,
                        relative,
                        "skipped",
                        reason="Not a regular file or directory",
                    )
            except OSError as exc:
                self.store.finish_entry(
                    job_id,
                    relative,
                    "unreadable",
                    reason=f"{type(exc).__name__}: {exc}"[:500],
                )
        return bool(self.store.pending(job_id, 1))
