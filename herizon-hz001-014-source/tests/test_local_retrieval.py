from datetime import datetime, timezone
from pathlib import Path

from li.local_retrieval import CHUNK_LINES, LocalRetriever, ManifestCatalog


def test_manifest_retrieval_indexes_allowed_text_and_excludes_env(tmp_path: Path):
    allowed = tmp_path / "project" / "answer.md"
    allowed.parent.mkdir()
    allowed.write_text("The durable decision is manifest-backed retrieval.\n", encoding="utf-8")
    denied = tmp_path / "project" / ".env"
    denied.write_text("API_KEY=must-not-index\n", encoding="utf-8")
    paths = tmp_path / ".MANIFEST.paths.txt"
    paths.write_text(f"{allowed}\n{denied}\n", encoding="utf-8")
    note = tmp_path / ".MANIFEST.md"
    note.write_text("# test manifest\n\n**Generated:** 2026-09-03 00:00:00 local\n", encoding="utf-8")

    catalog = ManifestCatalog.from_drive_notes(
        [note], now=datetime(2026, 9, 3, tzinfo=timezone.utc), max_age_days=7
    )
    retriever = LocalRetriever(tmp_path / "retrieval.sqlite3")
    receipt = retriever.refresh(catalog)
    hits = retriever.search("durable decision", limit=3)

    assert receipt.indexed == 1
    assert receipt.denied == 1
    assert [(hit.path, hit.line_start) for hit in hits] == [(str(allowed), 1)]
    assert hits[0].line_end == 1
    assert hits[0].content_hash.startswith("sha256:")
    assert hits[0].generation == catalog.generation
    assert "must-not-index" not in hits[0].excerpt


def test_denied_path_is_never_disclosed_in_a_receipt_or_result(tmp_path: Path):
    denied = tmp_path / "credentials" / "token-not-for-index.txt"
    denied.parent.mkdir()
    denied.write_text("must never be opened", encoding="utf-8")
    paths = tmp_path / ".MANIFEST.paths.txt"
    paths.write_text(f"{denied}\n", encoding="utf-8")
    note = tmp_path / ".MANIFEST.md"
    note.write_text("**Generated:** 2026-09-03 00:00:00 local\n", encoding="utf-8")

    catalog = ManifestCatalog.from_drive_notes([note], now=datetime(2026, 9, 3, tzinfo=timezone.utc),
                                               max_age_days=7)
    receipt = LocalRetriever(tmp_path / "retrieval.sqlite3").refresh(catalog)

    assert receipt.indexed == 0
    assert receipt.denied == 1
    assert "token-not-for-index" not in repr(receipt)


def test_stale_manifest_refuses_refresh(tmp_path: Path):
    note = tmp_path / ".MANIFEST.md"
    note.write_text("**Generated:** 2026-08-20 00:00:00 local\n", encoding="utf-8")

    try:
        ManifestCatalog.from_drive_notes(
            [note], now=datetime(2026, 9, 3, tzinfo=timezone.utc), max_age_days=7
        )
    except ValueError as error:
        assert "stale" in str(error)
    else:
        raise AssertionError("stale manifest was accepted")


def test_manifest_refresh_is_resumable_in_bounded_slices(tmp_path: Path):
    first = tmp_path / "one.md"
    second = tmp_path / "two.md"
    first.write_text("first indexed fact", encoding="utf-8")
    second.write_text("second indexed fact", encoding="utf-8")
    paths = tmp_path / ".MANIFEST.paths.txt"
    paths.write_text(f"{first}\n{second}\n", encoding="utf-8")
    note = tmp_path / ".MANIFEST.md"
    note.write_text("**Generated:** 2026-09-03 00:00:00 local\n", encoding="utf-8")
    catalog = ManifestCatalog.from_drive_notes([note], now=datetime(2026, 9, 3, tzinfo=timezone.utc),
                                               max_age_days=7)
    retriever = LocalRetriever(tmp_path / "retrieval.sqlite3")

    first_receipt = retriever.refresh(catalog, offset=0, max_paths=1)
    last_receipt = retriever.refresh(catalog, offset=first_receipt.next_offset, max_paths=1)

    assert first_receipt.next_offset == 1
    assert last_receipt.next_offset is None
    assert retriever.search("second indexed", limit=1)[0].path == str(second)


def test_manifest_refresh_adds_only_new_fts_rows_after_the_first_slice(tmp_path: Path):
    first = tmp_path / "one.md"
    second = tmp_path / "two.md"
    first.write_text("first indexed fact", encoding="utf-8")
    second.write_text("second indexed fact", encoding="utf-8")
    paths = tmp_path / ".MANIFEST.paths.txt"
    paths.write_text(f"{first}\n{second}\n", encoding="utf-8")
    note = tmp_path / ".MANIFEST.md"
    note.write_text("**Generated:** 2026-09-03 00:00:00 local\n", encoding="utf-8")
    catalog = ManifestCatalog.from_drive_notes([note], now=datetime(2026, 9, 3, tzinfo=timezone.utc),
                                               max_age_days=7)
    retriever = LocalRetriever(tmp_path / "retrieval.sqlite3")

    retriever.refresh(catalog, offset=0, max_paths=1)
    statements: list[str] = []
    retriever._conn.set_trace_callback(statements.append)
    retriever.refresh(catalog, offset=1, max_paths=1)

    assert any("rowid >" in statement.lower() for statement in statements)
    assert not any("not in (select rowid from chunks_fts)" in statement.lower()
                   for statement in statements)


def test_first_slice_resets_even_when_its_file_needs_multiple_chunks(tmp_path: Path):
    source = tmp_path / "large.md"
    source.write_text("\n".join(f"line {number}" for number in range(CHUNK_LINES + 1)),
                      encoding="utf-8")
    paths = tmp_path / ".MANIFEST.paths.txt"
    paths.write_text(f"{source}\n", encoding="utf-8")
    note = tmp_path / ".MANIFEST.md"
    note.write_text("**Generated:** 2026-09-03 00:00:00 local\n", encoding="utf-8")
    catalog = ManifestCatalog.from_drive_notes([note], now=datetime(2026, 9, 3, tzinfo=timezone.utc),
                                               max_age_days=7)
    retriever = LocalRetriever(tmp_path / "retrieval.sqlite3")

    retriever.refresh(catalog, offset=0, max_paths=1)
    retriever.refresh(catalog, offset=0, max_paths=1)

    assert retriever._conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 2
