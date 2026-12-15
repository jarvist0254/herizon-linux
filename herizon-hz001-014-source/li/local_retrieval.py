"""Manifest-backed local text retrieval for the local inference surfaces only."""
from __future__ import annotations

import os
import re
import sqlite3
import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


TEXT_SUFFIXES = frozenset({".md", ".txt", ".py", ".ps1", ".json", ".yaml", ".yml", ".csv"})
MAX_BYTES = 1_000_000
CHUNK_LINES = 80
_GENERATED = re.compile(r"\*\*Generated:\*\*\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")


def _source_path(path_text: str) -> Path:
    """Resolve drive-manifest Windows paths when this service runs in WSL."""
    match = re.match(r"^([A-Za-z]):\\(.*)$", path_text)
    if match:
        return Path("/mnt") / match.group(1).lower() / match.group(2).replace("\\", "/")
    return Path(path_text)


def _eligible(path_text: str) -> bool:
    low = path_text.replace("/", "\\").lower()
    name = Path(low).name
    if name == ".env" or name.startswith(".env."):
        return False
    if any(token in low for token in ("\\.ssh\\", "\\.gnupg\\", "\\appdata\\",
                                      "\\program files\\", "\\windows\\", "\\secrets\\",
                                      "\\credentials\\", "\\wallet")):
        return False
    if any(token in name for token in ("token", "secret", "password", "credential", "private_key")):
        return False
    return Path(name).suffix in TEXT_SUFFIXES


@dataclass(frozen=True)
class ManifestCatalog:
    paths: tuple[str, ...]
    generation: str

    @classmethod
    def from_drive_notes(cls, notes: list[Path], *, now: datetime,
                         max_age_days: int) -> "ManifestCatalog":
        all_paths: list[str] = []
        generations: list[str] = []
        for note in notes:
            text = Path(note).read_text(encoding="utf-8", errors="replace")
            match = _GENERATED.search(text)
            if match is None:
                raise ValueError("manifest generation missing")
            generated = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            if (now.astimezone(timezone.utc) - generated).days > max_age_days:
                raise ValueError("manifest is stale")
            path_file = Path(note).with_name(".MANIFEST.paths.txt")
            all_paths.extend(line.strip() for line in path_file.read_text(
                encoding="utf-8", errors="replace").splitlines() if line.strip())
            generations.append(generated.isoformat().replace("+00:00", "Z"))
        return cls(paths=tuple(all_paths), generation="|".join(generations))


@dataclass(frozen=True)
class RefreshReceipt:
    indexed: int
    denied: int
    generation: str
    next_offset: int | None = None


@dataclass(frozen=True)
class RetrievalHit:
    path: str
    line_start: int
    line_end: int
    excerpt: str
    content_hash: str
    generation: str


class LocalRetriever:
    def __init__(self, index_path: Path):
        self._conn = sqlite3.connect(index_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS chunks (path TEXT NOT NULL, line_start INTEGER NOT NULL, "
            "line_end INTEGER NOT NULL DEFAULT 1, excerpt TEXT NOT NULL, "
            "content_hash TEXT NOT NULL DEFAULT '', generation TEXT NOT NULL DEFAULT '')"
        )
        # Existing early preview indexes lacked provenance columns.  Upgrade
        # in place before clearing/rebuilding so an interrupted rollout never
        # leaves a schema that claims a successful refresh but cannot cite it.
        fields = {row[1] for row in self._conn.execute("PRAGMA table_info(chunks)")}
        for name, clause in (("line_end", "INTEGER NOT NULL DEFAULT 1"),
                             ("content_hash", "TEXT NOT NULL DEFAULT ''")):
            if name not in fields:
                self._conn.execute(f"ALTER TABLE chunks ADD COLUMN {name} {clause}")
        self._conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(path UNINDEXED, excerpt)"
        )
        self._conn.commit()

    def refresh(self, catalog: ManifestCatalog, *, offset: int = 0,
                max_paths: int | None = None) -> RefreshReceipt:
        """Refresh one bounded manifest slice without ever crawling a drive.

        The manifests currently contain millions of entries.  A caller that
        wants a full rebuild can resume from ``next_offset``; a default call is
        kept whole-catalog for small test/private catalogs.
        """
        if offset < 0 or offset > len(catalog.paths):
            raise ValueError("offset is outside the manifest catalog")
        if max_paths is not None and max_paths < 1:
            raise ValueError("max_paths must be positive")
        stop = len(catalog.paths) if max_paths is None else min(len(catalog.paths), offset + max_paths)
        indexed = denied = 0
        rows: list[tuple[str, int, int, str, str, str]] = []
        for path_text in catalog.paths[offset:stop]:
            if not _eligible(path_text):
                denied += 1
                continue
            source = _source_path(path_text)
            if not source.is_file() and os.name == "nt" and Path(path_text).is_file():
                source = Path(path_text)
            try:
                if not source.is_file() or source.stat().st_size > MAX_BYTES:
                    continue
                lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            content_hash = "sha256:" + hashlib.sha256(
                "\n".join(lines).encode("utf-8")
            ).hexdigest()
            file_indexed = False
            for line_offset in range(0, len(lines), CHUNK_LINES):
                excerpt = "\n".join(lines[line_offset:line_offset + CHUNK_LINES]).strip()
                if not excerpt:
                    continue
                rows.append((path_text, line_offset + 1, min(line_offset + CHUNK_LINES, len(lines)),
                             excerpt, content_hash, catalog.generation))
                file_indexed = True
            indexed += int(file_indexed)
        with self._conn:
            if offset == 0:
                self._conn.execute("DELETE FROM chunks")
                self._conn.execute("DELETE FROM chunks_fts")
            first_new_rowid = self._conn.execute(
                "SELECT COALESCE(MAX(rowid), 0) FROM chunks"
            ).fetchone()[0]
            self._conn.executemany(
                "INSERT INTO chunks(path, line_start, line_end, excerpt, content_hash, generation) "
                "VALUES (?, ?, ?, ?, ?, ?)", rows
            )
            fts_rows = self._conn.execute(
                "SELECT rowid, path, excerpt FROM chunks WHERE generation = ? "
                "AND rowid > ?", (catalog.generation, first_new_rowid)
            ).fetchall()
            self._conn.executemany(
                "INSERT INTO chunks_fts(rowid, path, excerpt) VALUES (?, ?, ?)", fts_rows
            )
        return RefreshReceipt(indexed=indexed, denied=denied, generation=catalog.generation,
                              next_offset=stop if stop < len(catalog.paths) else None)

    def search(self, query: str, limit: int) -> list[RetrievalHit]:
        terms = [term.lower() for term in re.findall(r"[A-Za-z0-9_]{2,}", query)]
        if not terms or limit < 1:
            return []
        expression = " AND ".join(terms)
        rows = self._conn.execute(
            "SELECT c.path, c.line_start, c.line_end, c.excerpt, c.content_hash, c.generation "
            "FROM chunks_fts f JOIN chunks c ON c.rowid = f.rowid "
            "WHERE chunks_fts MATCH ? LIMIT ?", (expression, limit)
        ).fetchall()
        return [RetrievalHit(path=row["path"], line_start=row["line_start"],
                             line_end=row["line_end"], excerpt=row["excerpt"],
                             content_hash=row["content_hash"], generation=row["generation"])
                for row in rows]
