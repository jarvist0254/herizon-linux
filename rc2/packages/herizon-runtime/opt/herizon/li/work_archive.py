"""Read-only, inert historical archive. This module has no execution imports."""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Mapping

from li.work_archive_bundle import ARCHIVE_TABLES, validate_work_archive_version1

APPLICATION_ID = 0x485A4152

def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)

@dataclass(frozen=True)
class ArchivedWorkRecord:
    source_table: str
    record_json: str
    @property
    def data(self) -> dict[str, Any]:
        value = json.loads(self.record_json)
        return json.loads(json.dumps(value, ensure_ascii=False))

def write_archive(path: Path | str, bundle: Mapping[str, Any]) -> None:
    """Publish one archive file without overwriting an existing path."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation is intentional: a failed or prior archive is never replaced.
    with p.open("xb"):
        pass
    try:
        db = sqlite3.connect(p)
        try:
            db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            db.executescript("""
                CREATE TABLE archive_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE archive_records(
                    source_table TEXT NOT NULL, ordinal INTEGER NOT NULL,
                    record_json TEXT NOT NULL, sha256 TEXT NOT NULL,
                    PRIMARY KEY(source_table, ordinal));
                CREATE TABLE archive_evidence(
                    evidence_id TEXT PRIMARY KEY, kind TEXT NOT NULL,
                    sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL, blob BLOB NOT NULL);
            """)
            # Validate only after writing to the private newly-created file; callers may
            # deliberately construct malformed files to test reader rejection.
            meta = bundle.get("evidence", {}) if isinstance(bundle, Mapping) else {}
            # Bundle JSON carries metadata; byte payloads live in archive_evidence.
            stored_bundle = dict(bundle) if isinstance(bundle, Mapping) else {}
            stored_bundle["evidence"] = {
                eid: {k: v for k, v in ev.items() if k != "blob"}
                for eid, ev in meta.items() if isinstance(ev, Mapping)
            }
            db.execute("INSERT INTO archive_meta VALUES (?,?)", ("bundle", _canonical(stored_bundle)))
            records = bundle.get("records", {}) if isinstance(bundle, Mapping) else {}
            for table, rows in records.items():
                for ordinal, row in enumerate(rows):
                    raw = _canonical(row)
                    db.execute("INSERT INTO archive_records VALUES (?,?,?,?)",
                               (table, ordinal, raw, hashlib.sha256(raw.encode()).hexdigest()))
            for evidence_id, ev in meta.items():
                if not isinstance(ev, Mapping):
                    continue
                blob = ev.get("blob", b"")
                if not isinstance(blob, (bytes, bytearray)):
                    blob = b""
                blob = bytes(blob)
                sha = ev.get("sha256") or hashlib.sha256(blob).hexdigest()
                db.execute("INSERT INTO archive_evidence VALUES (?,?,?,?,?)",
                           (evidence_id, ev.get("kind", "blob"), sha, int(ev.get("size_bytes", len(blob))), blob))
            db.commit()
        finally:
            db.close()
    except Exception:
        # Leave the created artifact for diagnosis; never overwrite or silently replace it.
        raise

class WorkArchive:
    """Immutable reader exposing historical records and evidence only."""
    def __init__(self, path: Path | str):
        p = Path(path).resolve()
        wal = Path(str(p) + "-wal")
        if wal.exists() and wal.stat().st_size:
            raise ValueError("non-quiescent archive WAL")
        try:
            self._db = sqlite3.connect(p.as_uri() + "?mode=ro&immutable=1", uri=True)
            self._db.execute("PRAGMA query_only=ON")
            if self._db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
                raise ValueError("not a work archive")
            row = self._db.execute("SELECT value FROM archive_meta WHERE key='bundle'").fetchone()
            if not row:
                raise ValueError("malformed archive: missing bundle")
            bundle = json.loads(row[0])
            validate_work_archive_version1(bundle)
            self._validate_storage(bundle)
            self._bundle = bundle
        except Exception as exc:
            try:
                self._db.close()
            except Exception:
                pass
            if isinstance(exc, ValueError):
                raise
            raise ValueError(f"malformed work archive: {exc}") from exc

    def _validate_storage(self, bundle: Mapping[str, Any]) -> None:
        expected = {(t, i): hashlib.sha256(_canonical(r).encode()).hexdigest()
                    for t, rows in bundle["records"].items() for i, r in enumerate(rows)}
        actual = {(t, i): sha for t, i, raw, sha in self._db.execute(
            "SELECT source_table,ordinal,record_json,sha256 FROM archive_records")}
        if set(expected) != set(actual):
            raise ValueError("archive record storage mismatch")
        for (table, ordinal), sha in actual.items():
            raw = self._db.execute("SELECT record_json FROM archive_records WHERE source_table=? AND ordinal=?",
                                   (table, ordinal)).fetchone()[0]
            if sha != hashlib.sha256(raw.encode()).hexdigest() or sha != expected[(table, ordinal)]:
                raise ValueError("archive record digest mismatch")
        for eid, ev in bundle["evidence"].items():
            row = self._db.execute("SELECT kind,sha256,size_bytes,blob FROM archive_evidence WHERE evidence_id=?",
                                   (eid,)).fetchone()
            if row is None or row[0] != ev["kind"] or row[1] != ev["sha256"] or row[2] != ev["size_bytes"]:
                raise ValueError(f"evidence metadata mismatch: {eid}")
            if len(row[3]) != row[2] or hashlib.sha256(row[3]).hexdigest() != row[1]:
                raise ValueError(f"evidence bytes mismatch: {eid}")
        n = self._db.execute("SELECT count(*) FROM archive_evidence").fetchone()[0]
        if n != len(bundle["evidence"]):
            raise ValueError("unexpected evidence rows")

    def close(self) -> None:
        self._db.close()

    def list_goals(self) -> tuple[ArchivedWorkRecord, ...]:
        return self.records("goals")

    def records(self, source_table: str, goal_id: str | None = None) -> tuple[ArchivedWorkRecord, ...]:
        # Accept the design's records(goal_id, source_table) spelling as well as the
        # stable source_table-first form used by existing callers.
        if source_table not in ARCHIVE_TABLES and goal_id in ARCHIVE_TABLES:
            source_table, goal_id = goal_id, source_table
        if source_table not in ARCHIVE_TABLES:
            raise ValueError("unknown archive table")
        result = []
        for raw, sha in self._db.execute("SELECT record_json,sha256 FROM archive_records WHERE source_table=? ORDER BY ordinal", (source_table,)):
            if hashlib.sha256(raw.encode()).hexdigest() != sha:
                raise ValueError("archive record digest mismatch")
            rec = ArchivedWorkRecord(source_table, raw)
            if goal_id is not None:
                d = rec.data
                if d.get("goal_id") != goal_id and d.get("task_id") != goal_id and d.get("id") != goal_id:
                    continue
            result.append(rec)
        return tuple(result)

    def read_evidence(self, evidence_id: str) -> bytes | None:
        row = self._db.execute("SELECT blob,sha256,size_bytes FROM archive_evidence WHERE evidence_id=?", (evidence_id,)).fetchone()
        if row is None:
            return None
        blob, sha, size = row
        if len(blob) != size or hashlib.sha256(blob).hexdigest() != sha:
            raise ValueError("evidence digest mismatch")
        return bytes(blob)

    def bundle(self) -> dict[str, Any]:
        return json.loads(_canonical(self._bundle))

    @property
    def archive_meta(self) -> dict[str, Any]:
        return self.bundle()["archive_meta"]

    def all_table_counts(self) -> dict[str, int]:
        return {table: self._db.execute("SELECT count(*) FROM archive_records WHERE source_table=?", (table,)).fetchone()[0]
                for table in ARCHIVE_TABLES}
