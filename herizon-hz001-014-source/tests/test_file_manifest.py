import hashlib
import os
import stat
import struct
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from li.file_manifest import FileManifest, ManifestUnavailable, StaleCitation, StaleCursor
from li.os_assistance_protocol import Citation, SearchHit, SearchPage


LINUX_TRAVERSAL = pytest.mark.skipif(os.name != "posix", reason="secure selected-root traversal uses Linux descriptor APIs")


def _index(tmp_path, **kwargs):
    return FileManifest(tmp_path / "state", tmp_path / "cache", **kwargs)


def _complete_index(index, root_id):
    page = index.reconcile(root_id)
    while not page.complete and page.next_cursor:
        page = index.reconcile(root_id, page.next_cursor)
    return page


def test_new_manifest_has_no_implicit_roots_and_private_storage(tmp_path):
    index = _index(tmp_path)

    assert index.list_roots() == ()
    assert not index.search("private", []).results
    assert (tmp_path / "state" / "herizon" / "index").is_dir()
    assert (tmp_path / "cache" / "herizon" / "index").is_dir()
    assert index._connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / "state" / "herizon").stat().st_mode) == 0o700
        assert stat.S_IMODE((tmp_path / "state" / "herizon" / "index").stat().st_mode) == 0o700
        assert stat.S_IMODE((tmp_path / "cache" / "herizon" / "index").stat().st_mode) == 0o700


@pytest.mark.parametrize("limits", [
    {"file_limit": 10_001},
    {"text_file_bytes": 1024 * 1024 + 1},
    {"total_text_bytes": 128 * 1024 * 1024 + 1},
    {"depth": 33},
    {"readers": 3},
    {"slice_seconds": 30.01},
])
def test_security_limits_cannot_be_expanded(tmp_path, limits):
    with pytest.raises(ValueError, match="lowered"):
        _index(tmp_path, limits=limits)


@LINUX_TRAVERSAL
def test_user_selects_root_and_reconcile_writes_views_only_to_private_cache(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    (selected / "planning-note.md").write_text("Herizon local search acceptance", encoding="utf-8")
    index = _index(tmp_path)

    root = index.add_root(selected)
    page = index.reconcile(root.root_id)

    assert any(item.root_id == root.root_id and item.canonical_identity == root.canonical_identity for item in index.list_roots())
    assert index.root_path(root.root_id) == selected
    assert isinstance(page, SearchPage) and page.complete is True
    assert page.next_cursor is None
    cache = tmp_path / "cache" / "herizon" / "index"
    assert (cache / ".MANIFEST.md").is_file()
    assert (cache / ".MANIFEST.paths.txt").read_text(encoding="utf-8").splitlines() == ["planning-note.md"]
    assert not (selected / ".MANIFEST.md").exists()
    assert not (selected / ".MANIFEST.paths.txt").exists()


@LINUX_TRAVERSAL
def test_search_returns_only_current_text_hits_with_citations(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    target = selected / "meeting.md"
    target.write_text("notes about the herizon release", encoding="utf-8")
    index = _index(tmp_path)
    root = index.add_root(selected)
    _complete_index(index, root.root_id)

    page = index.search("herizon release", [root.root_id])

    assert page.complete is True
    assert len(page.results) == 1
    hit = page.results[0]
    assert isinstance(hit, SearchHit)
    assert hit.display_name == "meeting.md"
    assert "herizon release" in hit.excerpt.lower()
    current = index.read_current(hit.citation)
    assert current.text == target.read_text(encoding="utf-8")
    assert current.digest == hit.citation.digest


@LINUX_TRAVERSAL
def test_same_size_same_mtime_byte_replacement_invalidates_cached_citation(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    target = selected / "note.txt"
    target.write_bytes(b"herizonword")
    index = _index(tmp_path)
    root = index.add_root(selected)
    _complete_index(index, root.root_id)
    old_hit = index.search("herizonword", [root.root_id]).results[0]
    prior = target.stat()
    target.write_bytes(b"different!!")
    assert target.stat().st_size == prior.st_size
    os.utime(target, ns=(prior.st_atime_ns, prior.st_mtime_ns))

    with pytest.raises(StaleCitation):
        index.read_current(old_hit.citation)
    refreshed = index.search("herizonword", [root.root_id])
    assert refreshed.results == ()
    assert refreshed.stale_reason is not None


@LINUX_TRAVERSAL
def test_new_file_after_complete_scan_does_not_claim_complete_absence(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    index = _index(tmp_path)
    root = index.add_root(selected)
    assert _complete_index(index, root.root_id).complete

    (selected / "later.txt").write_text("newly added material", encoding="utf-8")

    page = index.search("newly added", [root.root_id])

    assert page.results == ()
    assert page.complete is False
    assert page.stale_reason in {"tree_changed", "watch_event"}


@LINUX_TRAVERSAL
def test_in_place_same_size_restored_mtime_edit_invalidates_negative_search(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    target = selected / "note.txt"
    target.write_bytes(b"old term")
    index = _index(tmp_path)
    root = index.add_root(selected)
    assert _complete_index(index, root.root_id).complete
    before = target.stat()

    target.write_bytes(b"new term")
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))

    page = index.search("new term", [root.root_id])

    assert page.results == ()
    assert page.complete is False
    assert page.stale_reason in {"watch_event", "watch_overflow", "watch_lost"}


@LINUX_TRAVERSAL
def test_renamed_or_deleted_file_cannot_be_read_from_an_old_citation(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    target = selected / "old.txt"
    target.write_text("current content", encoding="utf-8")
    index = _index(tmp_path)
    root = index.add_root(selected)
    _complete_index(index, root.root_id)
    citation = index.search("current", [root.root_id]).results[0].citation

    target.rename(selected / "new.txt")

    with pytest.raises(StaleCitation):
        index.read_current(citation)
    assert not index.search("old.txt", [root.root_id]).results


@LINUX_TRAVERSAL
def test_reconcile_publishes_a_new_generation_and_old_citations_go_stale(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    target = selected / "one.md"
    target.write_text("generation one", encoding="utf-8")
    index = _index(tmp_path)
    root = index.add_root(selected)
    _complete_index(index, root.root_id)
    citation = index.search("generation one", [root.root_id]).results[0].citation
    target.write_text("generation two", encoding="utf-8")

    result = _complete_index(index, root.root_id)

    assert result.complete
    assert index.search("generation two", [root.root_id]).results[0].citation.generation > citation.generation
    with pytest.raises(StaleCitation):
        index.read_current(citation)


@LINUX_TRAVERSAL
def test_revoking_root_removes_search_authority_and_invalidates_citations(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    (selected / "note.txt").write_text("herizon private note", encoding="utf-8")
    index = _index(tmp_path)
    root = index.add_root(selected)
    _complete_index(index, root.root_id)
    citation = index.search("private", [root.root_id]).results[0].citation

    index.revoke_root(root.root_id)

    assert index.list_roots() == ()
    assert index.search("private", [root.root_id]).results == ()
    with pytest.raises(StaleCitation):
        index.root_path(root.root_id)
    with pytest.raises(StaleCitation):
        index.read_current(citation)


def test_root_replacement_at_same_path_revokes_old_identity(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    index = _index(tmp_path)
    root = index.add_root(selected)
    moved = tmp_path / "old-documents"
    selected.rename(moved)
    selected.mkdir()

    with pytest.raises(StaleCitation):
        index.root_path(root.root_id)
    assert index.list_roots() == ()


@LINUX_TRAVERSAL
def test_symlink_root_is_refused_and_symlink_children_are_never_indexed(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "private.txt"
    secret.write_text("external-content", encoding="utf-8")
    try:
        (selected / "linked.txt").symlink_to(secret)
        (selected / "linked-dir").symlink_to(outside, target_is_directory=True)
        alias = tmp_path / "Documents-alias"
        alias.symlink_to(selected, target_is_directory=True)
        parent_alias = tmp_path / "parent-alias"
        parent_alias.symlink_to(tmp_path, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable for this account/filesystem")
    index = _index(tmp_path)

    with pytest.raises((ValueError, PermissionError)):
        index.add_root(alias)
    with pytest.raises((ValueError, PermissionError)):
        index.add_root(parent_alias / "Documents")
    root = index.add_root(selected)
    _complete_index(index, root.root_id)

    assert index.search("external-content", [root.root_id]).results == ()
    assert index.search("linked.txt", [root.root_id]).results == ()


@LINUX_TRAVERSAL
def test_credentials_and_environment_secret_paths_are_excluded(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    for directory in (".ssh", ".aws", ".gnupg"):
        secret_dir = selected / directory
        secret_dir.mkdir()
        (secret_dir / "credential.txt").write_text("herizon-secret-token", encoding="utf-8")
    (selected / ".env").write_text("herizon-secret-token", encoding="utf-8")
    (selected / ".env.production").write_text("herizon-secret-token", encoding="utf-8")
    (selected / "safe.txt").write_text("ordinary release notes", encoding="utf-8")
    index = _index(tmp_path)
    root = index.add_root(selected)
    _complete_index(index, root.root_id)

    assert index.search("herizon-secret-token", [root.root_id]).results == ()
    assert index.search("credential.txt", [root.root_id]).results == ()
    assert len(index.search("release notes", [root.root_id]).results) == 1


@pytest.mark.skipif(os.name != "posix", reason="Linux mount and pseudo-filesystem checks require POSIX")
def test_pseudofilesystem_root_is_refused(tmp_path):
    import li.file_manifest as manifest_module

    with pytest.raises(ValueError, match="Pseudo-filesystem"):
        manifest_module._open_root(Path("/proc"), 0)


@pytest.mark.skipif(os.name != "posix", reason="Linux mount identity is required")
def test_root_is_refused_when_mount_identity_cannot_be_verified(tmp_path, monkeypatch):
    selected = tmp_path / "Documents"
    selected.mkdir()
    index = _index(tmp_path)
    import li.file_manifest as manifest_module
    monkeypatch.setattr(manifest_module, "_mount_details", lambda _path: ("unavailable", "unknown"))

    with pytest.raises(ValueError, match="safe readable directory"):
        index.add_root(selected)


@LINUX_TRAVERSAL
def test_control_character_filenames_are_not_published_as_search_results(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    (selected / "forged\nresult.txt").write_text("herizon marker", encoding="utf-8")
    index = _index(tmp_path)
    root = index.add_root(selected)

    page = index.reconcile(root.root_id)
    results = index.search("herizon marker", [root.root_id])

    assert page.complete is False
    assert results.results == ()
    assert results.complete is False


def test_malformed_control_character_citation_is_rejected_cleanly(tmp_path):
    index = _index(tmp_path)
    citation = Citation("root-id", "note\x00.txt", 1, 4, 1, "0" * 64, "text")

    with pytest.raises(StaleCitation):
        index.read_current(citation)


@LINUX_TRAVERSAL
def test_file_limit_returns_partial_page_and_opaque_resumable_cursor(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    for name in ("a.txt", "b.txt", "c.txt"):
        (selected / name).write_text(name, encoding="utf-8")
    index = _index(tmp_path, limits={"file_limit": 2})
    root = index.add_root(selected)

    partial = index.reconcile(root.root_id)

    assert partial.complete is False
    assert partial.stale_reason == "file_limit"
    assert partial.next_cursor and "/" not in partial.next_cursor
    continued = index.reconcile(root.root_id, partial.next_cursor)
    assert continued.complete is False
    assert continued.stale_reason == "file_limit"


@LINUX_TRAVERSAL
def test_per_file_and_total_text_limits_never_claim_complete_search(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    (selected / "one.txt").write_text("12345", encoding="utf-8")
    (selected / "two.txt").write_text("67890", encoding="utf-8")
    index = _index(tmp_path, limits={"text_file_bytes": 4, "total_text_bytes": 6})
    root = index.add_root(selected)

    partial = index.reconcile(root.root_id)

    assert partial.complete is False
    assert partial.next_cursor
    assert partial.stale_reason in {"file_size_limit", "text_bytes_limit"}


@LINUX_TRAVERSAL
def test_depth_limit_is_reported_as_partial_instead_of_absence(tmp_path):
    selected = tmp_path / "Documents"
    deep = selected / "one" / "two" / "three"
    deep.mkdir(parents=True)
    (deep / "note.txt").write_text("deep note", encoding="utf-8")
    index = _index(tmp_path, limits={"depth": 2})
    root = index.add_root(selected)

    partial = index.reconcile(root.root_id)

    assert partial.complete is False
    assert partial.stale_reason == "depth_limit"
    assert partial.next_cursor


@LINUX_TRAVERSAL
def test_time_slice_returns_a_cursor_that_resumes_the_same_generation(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    for name in ("a.txt", "b.txt", "c.txt"):
        (selected / name).write_text("notes", encoding="utf-8")
    calls = {"count": 0, "resume": False}
    def clock():
        if calls["resume"]:
            return 0
        calls["count"] += 1
        return 31 if calls["count"] >= 3 else 0
    index = _index(tmp_path, limits={"slice_seconds": 30}, clock=clock)
    root = index.add_root(selected)

    partial = index.reconcile(root.root_id)
    assert partial.complete is False
    assert partial.stale_reason == "time_slice"
    assert partial.next_cursor
    calls["resume"] = True
    complete = index.reconcile(root.root_id, partial.next_cursor)
    assert complete.complete is True


def test_corrupt_database_is_quarantined_and_never_treated_as_current(tmp_path):
    database = tmp_path / "state" / "herizon" / "index" / "index.sqlite3"
    database.parent.mkdir(parents=True)
    if os.name == "posix":
        database.parent.chmod(0o700)
    database.write_bytes(b"not sqlite data")
    if os.name == "posix":
        database.chmod(0o600)

    index = _index(tmp_path)

    assert index.list_roots() == ()
    quarantined = tuple(database.parent.glob("index.sqlite3.corrupt-*"))
    assert len(quarantined) == 1
    assert quarantined[0].read_bytes() == b"not sqlite data"


@pytest.mark.skipif(os.name != "posix", reason="SQLite artifact mode checks are POSIX-specific")
def test_database_and_live_wal_artifacts_are_owned_private_regular_files(tmp_path):
    index = _index(tmp_path)
    directory = tmp_path / "state" / "herizon" / "index"

    for name in ("index.sqlite3", "index.sqlite3-wal", "index.sqlite3-shm"):
        artifact = directory / name
        assert artifact.is_file()
        info = artifact.stat()
        assert info.st_uid == os.geteuid()
        assert stat.S_IMODE(info.st_mode) == 0o600
    index.close()


@pytest.mark.skipif(os.name != "posix", reason="private directory ownership and mode checks are POSIX-specific")
def test_existing_group_writable_private_leaf_is_refused_without_chmod(tmp_path):
    state = tmp_path / "state" / "herizon" / "index"
    state.mkdir(parents=True)
    state.chmod(0o770)

    with pytest.raises(ManifestUnavailable):
        FileManifest(tmp_path / "state", tmp_path / "cache")

    assert stat.S_IMODE(state.stat().st_mode) == 0o770


@pytest.mark.skipif(os.name != "posix", reason="private directory ownership and mode checks are POSIX-specific")
def test_attacker_writable_ancestor_is_refused_without_chmod(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o775)

    with pytest.raises(ManifestUnavailable):
        FileManifest(shared / "state", tmp_path / "cache")

    assert stat.S_IMODE(shared.stat().st_mode) == 0o775


@pytest.mark.skipif(os.name != "posix", reason="private artifact modes are POSIX-specific")
def test_existing_unsafe_database_mode_is_refused_without_chmod(tmp_path):
    database = tmp_path / "state" / "herizon" / "index" / "index.sqlite3"
    database.parent.mkdir(parents=True)
    database.write_bytes(b"do not alter")
    database.chmod(0o640)

    with pytest.raises(ManifestUnavailable):
        FileManifest(tmp_path / "state", tmp_path / "cache")

    assert stat.S_IMODE(database.stat().st_mode) == 0o640
    assert database.read_bytes() == b"do not alter"


@pytest.mark.parametrize("suffix", ["-wal", "-shm"])
@pytest.mark.skipif(os.name != "posix", reason="SQLite sidecar symlink checks are POSIX-specific")
def test_sqlite_sidecar_symlinks_are_refused_before_open(tmp_path, suffix):
    state = tmp_path / "state" / "herizon" / "index"
    state.mkdir(parents=True)
    state.chmod(0o700)
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside sentinel")
    (state / f"index.sqlite3{suffix}").symlink_to(outside)

    with pytest.raises(ManifestUnavailable):
        FileManifest(tmp_path / "state", tmp_path / "cache")

    assert outside.read_bytes() == b"outside sentinel"
    assert (state / f"index.sqlite3{suffix}").is_symlink()


@pytest.mark.skipif(os.name != "posix", reason="SQLite artifact mode checks are POSIX-specific")
def test_existing_nonregular_database_leaf_is_refused(tmp_path):
    database = tmp_path / "state" / "herizon" / "index" / "index.sqlite3"
    database.mkdir(parents=True)

    with pytest.raises(ManifestUnavailable):
        FileManifest(tmp_path / "state", tmp_path / "cache")

    assert database.is_dir()


def test_close_releases_the_owned_sqlite_connection_idempotently(tmp_path):
    index = _index(tmp_path)

    index.close()
    index.close()

    with pytest.raises(Exception):
        index._connection.execute("SELECT 1")


@pytest.mark.skipif(os.name != "posix", reason="inotify requires Linux")
def test_inotify_overflow_event_makes_search_incomplete(tmp_path, monkeypatch):
    selected = tmp_path / "Documents"
    selected.mkdir()
    (selected / "note.txt").write_text("visible text", encoding="utf-8")
    index = _index(tmp_path)
    root = index.add_root(selected)
    assert _complete_index(index, root.root_id).complete
    watch_fd = index._watch_fds[root.root_id]
    payload = struct.pack("iIII", -1, 0x00004000, 0, 0)
    real_read = os.read
    delivered = False

    def overflow_once(fd, size):
        nonlocal delivered
        if fd == watch_fd and not delivered:
            delivered = True
            return payload
        if fd == watch_fd:
            raise BlockingIOError
        return real_read(fd, size)

    monkeypatch.setattr(os, "read", overflow_once)
    page = index.search("visible", [root.root_id])

    assert page.results == ()
    assert page.complete is False
    assert page.stale_reason == "watch_overflow"


@pytest.mark.skipif(os.name != "posix", reason="inotify requires Linux")
def test_watch_directory_limit_is_reported_as_partial(tmp_path, monkeypatch):
    selected = tmp_path / "Documents"
    (selected / "nested").mkdir(parents=True)
    (selected / "nested" / "note.txt").write_text("bounded coverage", encoding="utf-8")
    import li.file_manifest as manifest_module
    monkeypatch.setattr(manifest_module, "_MAX_WATCHED_DIRECTORIES", 1)
    index = _index(tmp_path)
    root = index.add_root(selected)

    page = index.reconcile(root.root_id)

    assert page.complete is False
    assert page.stale_reason == "watch_limit"
    search = index.search("bounded coverage", [root.root_id])
    assert search.complete is False


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="mode-bit permission revocation needs an unprivileged POSIX UID")
def test_revoked_read_permission_does_not_release_cached_excerpt(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    target = selected / "private.txt"
    target.write_text("credentialvalue", encoding="utf-8")
    index = _index(tmp_path)
    root = index.add_root(selected)
    _complete_index(index, root.root_id)
    target.chmod(0)
    try:
        page = index.search("credentialvalue", [root.root_id])
        assert page.results == ()
        assert page.stale_reason is not None
    finally:
        target.chmod(0o600)


@LINUX_TRAVERSAL
def test_two_reader_limit_is_enforced_while_current_reads_are_active(tmp_path, monkeypatch):
    selected = tmp_path / "Documents"
    selected.mkdir()
    for name in ("one.txt", "two.txt", "three.txt"):
        (selected / name).write_text(name * 100, encoding="utf-8")
    index = _index(tmp_path)
    root = index.add_root(selected)
    _complete_index(index, root.root_id)
    citations = [hit.citation for hit in index.search(".txt", [root.root_id]).results]
    assert len(citations) == 3

    import li.file_manifest as manifest_module

    original = manifest_module._read_fd_bytes
    lock = threading.Lock()
    both_entered = threading.Event()
    release = threading.Event()
    active = 0
    maximum_active = 0

    def slowed_read(fd, limit):
        nonlocal active, maximum_active
        with lock:
            active += 1
            maximum_active = max(maximum_active, active)
            if active == 2:
                both_entered.set()
        release.wait(timeout=3)
        try:
            return original(fd, limit)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(manifest_module, "_read_fd_bytes", slowed_read)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(index.read_current, citation) for citation in citations]
        assert both_entered.wait(timeout=3)
        release.set()
        reads = [future.result(timeout=5) for future in futures]

    assert len(reads) == 3
    assert maximum_active == 2


@LINUX_TRAVERSAL
def test_query_cursor_cannot_be_reused_for_another_root_or_query(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    for name in ("a.txt", "b.txt", "c.txt"):
        (selected / name).write_text("common", encoding="utf-8")
    index = _index(tmp_path, limits={"page_size": 1})
    root = index.add_root(selected)
    _complete_index(index, root.root_id)
    first = index.search("common", [root.root_id])
    assert first.next_cursor

    with pytest.raises(ValueError):
        index.search("different", [root.root_id], first.next_cursor)


@LINUX_TRAVERSAL
def test_search_streams_bounded_batches_and_paginates_across_multiple_roots(tmp_path, monkeypatch):
    import li.file_manifest as manifest_module

    left = tmp_path / "Alpha"
    right = tmp_path / "Beta"
    left.mkdir()
    right.mkdir()
    for number in range(5):
        (left / f"a-{number}.txt").write_text("shared searchable phrase", encoding="utf-8")
        (right / f"b-{number}.txt").write_text("shared searchable phrase", encoding="utf-8")

    index = _index(tmp_path, limits={"page_size": 2})
    roots = [index.add_root(left), index.add_root(right)]
    for root in roots:
        assert _complete_index(index, root.root_id).complete

    monkeypatch.setattr(manifest_module, "_SEARCH_BATCH_ROWS", 2)
    batches = []
    original_fetch = manifest_module._fetch_search_batch

    def tracked_fetch(cursor):
        rows = original_fetch(cursor)
        batches.append(len(rows))
        return rows

    monkeypatch.setattr(manifest_module, "_fetch_search_batch", tracked_fetch)
    cursor = None
    observed = []
    while True:
        page = index.search("shared searchable", [roots[1].root_id, roots[0].root_id], cursor)
        observed.extend((hit.citation.root_id, hit.citation.relative_path) for hit in page.results)
        if page.complete:
            assert page.next_cursor is None
            break
        assert page.next_cursor
        cursor = page.next_cursor

    expected = sorted(
        [(root.root_id, f"{prefix}-{number}.txt") for root, prefix in ((roots[0], "a"), (roots[1], "b")) for number in range(5)]
    )
    assert observed == expected
    assert len(observed) == len(set(observed)) == 10
    assert batches and max(batches) <= 2


@LINUX_TRAVERSAL
def test_directory_entry_budget_returns_partial_instead_of_materializing_unbounded_names(tmp_path, monkeypatch):
    import li.file_manifest as manifest_module

    selected = tmp_path / "Documents"
    selected.mkdir()
    for number in range(7):
        (selected / f"note-{number}.txt").write_text("bounded directory phrase", encoding="utf-8")

    monkeypatch.setattr(manifest_module, "_MAX_DIRECTORY_ENTRIES", 3)
    lengths = []
    original_names = manifest_module._bounded_directory_names

    def bounded_names(fd, limit):
        names, truncated = original_names(fd, limit)
        lengths.append(len(names))
        return names, truncated

    monkeypatch.setattr(manifest_module, "_bounded_directory_names", bounded_names)
    index = _index(tmp_path)
    root = index.add_root(selected)
    page = index.reconcile(root.root_id)

    assert page.complete is False
    assert page.stale_reason == "directory_entry_limit"
    assert page.next_cursor
    indexed = index._connection.execute(
        "SELECT COUNT(*) FROM files WHERE root_id=? AND generation=(SELECT current_generation FROM roots WHERE root_id=?)",
        (root.root_id, root.root_id),
    ).fetchone()[0]
    assert indexed <= 3
    assert lengths and max(lengths) <= 3
    search = index.search("bounded directory phrase", [root.root_id])
    assert search.complete is False
    assert search.stale_reason == "directory_entry_limit"


@LINUX_TRAVERSAL
def test_search_cursor_stays_bounded_with_32_roots_and_has_no_page_duplicates(tmp_path):
    roots = []
    index = _index(tmp_path, limits={"page_size": 1})
    for number in range(32):
        selected = tmp_path / f"Root-{number:02d}"
        selected.mkdir()
        (selected / "note.txt").write_text("all-roots pagination target", encoding="utf-8")
        root = index.add_root(selected)
        assert _complete_index(index, root.root_id).complete
        roots.append(root)

    root_ids = [root.root_id for root in roots]
    cursor = None
    seen = []
    while True:
        page = index.search("pagination target", root_ids, cursor)
        seen.extend((hit.citation.root_id, hit.citation.relative_path) for hit in page.results)
        if page.complete:
            assert page.next_cursor is None
            break
        assert page.next_cursor and len(page.next_cursor) <= 512
        cursor = page.next_cursor

    assert len(seen) == len(set(seen)) == 32
    assert set(root_id for root_id, _path in seen) == set(root_ids)


@LINUX_TRAVERSAL
def test_opaque_search_cursor_bounds_32_partial_root_resume_state(tmp_path):
    index = _index(tmp_path, limits={"file_limit": 1})
    roots = []
    for number in range(32):
        selected = tmp_path / f"Partial-{number:02d}"
        selected.mkdir()
        for file_number in range(2):
            (selected / f"note-{file_number}.txt").write_text("resume target", encoding="utf-8")
        root = index.add_root(selected)
        partial = index.reconcile(root.root_id)
        assert partial.complete is False and partial.next_cursor
        roots.append(root)

    root_ids = [root.root_id for root in roots]
    first = index.search("resume target", root_ids)
    assert first.complete is False and first.next_cursor
    assert len(first.next_cursor) <= 512
    second = index.search("resume target", root_ids, first.next_cursor)
    assert second.complete is False and second.next_cursor
    assert len(second.next_cursor) <= 512


@LINUX_TRAVERSAL
def test_search_rechecks_watch_after_matching_before_claiming_no_hits(tmp_path, monkeypatch):
    import li.file_manifest as manifest_module

    selected = tmp_path / "Documents"
    selected.mkdir()
    target = selected / "note.txt"
    target.write_text("old cached wording", encoding="utf-8")
    index = _index(tmp_path)
    root = index.add_root(selected)
    assert _complete_index(index, root.root_id).complete

    original_fetch = manifest_module._fetch_search_batch
    changed = False

    def edit_after_fetch(cursor):
        nonlocal changed
        rows = original_fetch(cursor)
        if not changed:
            prior = target.stat()
            target.write_text("new cached wording", encoding="utf-8")
            os.utime(target, ns=(prior.st_atime_ns, prior.st_mtime_ns))
            changed = True
        return rows

    monkeypatch.setattr(manifest_module, "_fetch_search_batch", edit_after_fetch)
    result = index.search("new cached", [root.root_id])

    assert changed
    assert result.results == ()
    assert result.complete is False
    assert result.stale_reason == "watch_event"


@LINUX_TRAVERSAL
def test_search_cursor_is_unknown_after_expiry_and_mismatched_scope_is_refused(tmp_path):
    now = [0.0]
    selected = tmp_path / "Documents"
    selected.mkdir()
    other = tmp_path / "Other"
    other.mkdir()
    for name in ("a.txt", "b.txt"):
        (selected / name).write_text("page target", encoding="utf-8")
    index = _index(tmp_path, limits={"page_size": 1}, clock=lambda: now[0])
    root = index.add_root(selected)
    other_root = index.add_root(other)
    assert _complete_index(index, root.root_id).complete
    first = index.search("page target", [root.root_id])
    assert first.next_cursor and len(first.next_cursor) <= 512

    with pytest.raises(ValueError):
        index.search("different", [root.root_id], first.next_cursor)
    with pytest.raises(ValueError):
        index.search("page target", [root.root_id, other_root.root_id], first.next_cursor)

    now[0] = 601.0
    with pytest.raises(ValueError, match="expired or unknown"):
        index.search("page target", [root.root_id], first.next_cursor)


@LINUX_TRAVERSAL
def test_search_work_deadline_returns_incomplete_instead_of_false_absence(tmp_path, monkeypatch):
    import li.file_manifest as manifest_module

    selected = tmp_path / "Documents"
    selected.mkdir()
    (selected / "note.txt").write_text("deadline target", encoding="utf-8")
    index = _index(tmp_path)
    root = index.add_root(selected)
    assert _complete_index(index, root.root_id).complete
    now = [0.0]
    index._clock = lambda: now[0]
    original_fetch = manifest_module._fetch_search_batch

    def expire_after_fetch(cursor):
        rows = original_fetch(cursor)
        now[0] = 31.0
        return rows

    monkeypatch.setattr(manifest_module, "_fetch_search_batch", expire_after_fetch)
    result = index.search("missing target", [root.root_id])

    assert result.results == ()
    assert result.complete is False
    assert result.stale_reason == "time_limit"
    assert result.next_cursor and len(result.next_cursor) <= 512


@LINUX_TRAVERSAL
def test_foreign_uid_children_are_not_indexed_and_reconcile_reports_partial(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    mine = selected / "mine.txt"
    mine.write_text("searchable by owner", encoding="utf-8")
    foreign_dir = selected / "other"
    foreign_dir.mkdir()
    (foreign_dir / "note.txt").write_text("hidden foreign content", encoding="utf-8")
    foreign_file = selected / "foreign.txt"
    foreign_file.write_text("another owner file", encoding="utf-8")
    try:
        os.chown(foreign_file, os.geteuid() + 1, -1)
        os.chown(foreign_dir, os.geteuid() + 1, -1)
    except OSError:
        pytest.skip("chown to a foreign UID is unavailable for this account/filesystem")
    index = _index(tmp_path)
    root = index.add_root(selected)

    page = index.reconcile(root.root_id)

    assert page.complete is False
    assert "owner_boundary" in (page.stale_reason or "")
    indexed = index._connection.execute(
        "SELECT relative_path FROM files WHERE root_id=? AND generation=(SELECT current_generation FROM roots WHERE root_id=?)",
        (root.root_id, root.root_id),
    ).fetchall()
    paths = {row[0] for row in indexed}
    assert "mine.txt" in paths
    assert "foreign.txt" not in paths and "other/note.txt" not in paths
    for query in ("hidden foreign content", "another owner file", "searchable by owner"):
        result = index.search(query, [root.root_id])
        assert result.results == ()
        assert result.complete is False
        assert "owner_boundary" in (result.stale_reason or "")


@LINUX_TRAVERSAL
def test_foreign_uid_root_is_refused(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    try:
        os.chown(selected, os.geteuid() + 1, -1)
    except OSError:
        pytest.skip("chown to a foreign UID is unavailable for this account/filesystem")
    index = _index(tmp_path)

    with pytest.raises(ValueError, match="safe readable directory"):
        index.add_root(selected)


@LINUX_TRAVERSAL
def test_deleted_file_is_absent_from_a_fresh_generation_and_old_citation_is_stale(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    target = selected / "removed.txt"
    target.write_text("content that will be removed", encoding="utf-8")
    index = _index(tmp_path)
    root = index.add_root(selected)
    _complete_index(index, root.root_id)
    citation = index.search("will be removed", [root.root_id]).results[0].citation

    target.unlink()
    result = _complete_index(index, root.root_id)

    assert result.complete
    assert result.next_cursor is None
    assert result.stale_reason is None
    assert index.search("will be removed", [root.root_id]).results == ()
    with pytest.raises(StaleCitation):
        index.read_current(citation)


@LINUX_TRAVERSAL
def test_recreated_file_at_same_path_with_restored_metadata_is_stale(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    target = selected / "note.txt"
    target.write_bytes(b"recreated bytes")
    index = _index(tmp_path)
    root = index.add_root(selected)
    _complete_index(index, root.root_id)
    citation = index.search("recreated bytes", [root.root_id]).results[0].citation
    prior = target.stat()

    target.unlink()
    target.write_bytes(b"recreated bytes")
    os.utime(target, ns=(prior.st_atime_ns, prior.st_mtime_ns))
    if (target.stat().st_ino, target.stat().st_dev) == (prior.st_ino, prior.st_dev):
        pytest.skip("filesystem reuses inode numbers; the identity check cannot be exercised")

    with pytest.raises(StaleCitation):
        index.read_current(citation)


@LINUX_TRAVERSAL
def test_partial_reconcile_cursor_is_rejected_after_tree_change(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    for name in ("a.txt", "b.txt", "c.txt"):
        (selected / name).write_text("notes", encoding="utf-8")
    index = _index(tmp_path, limits={"file_limit": 2})
    root = index.add_root(selected)
    partial = index.reconcile(root.root_id)
    assert partial.complete is False and partial.next_cursor

    (selected / "d.txt").write_text("new arrival", encoding="utf-8")

    with pytest.raises(StaleCursor):
        index.reconcile(root.root_id, partial.next_cursor)


@pytest.mark.parametrize("limits,reason", [
    ({"file_limit": 10_001}, "lowered"),
    ({"text_file_bytes": 1024 * 1024 + 1}, "lowered"),
    ({"total_text_bytes": 128 * 1024 * 1024 + 1}, "lowered"),
    ({"depth": 33}, "lowered"),
    ({"readers": 3}, "lowered"),
    ({"slice_seconds": 30.01}, "lowered"),
    ({"page_size": 101}, "lowered"),
    ({"file_limit": 0}, "lowered"),
    ({"text_file_bytes": 0}, "lowered"),
    ({"total_text_bytes": -1}, "lowered"),
    ({"depth": 0}, "lowered"),
    ({"readers": 0}, "lowered"),
    ({"page_size": 0}, "lowered"),
    ({"slice_seconds": 0}, "lowered"),
    ({"file_limit": -5}, "lowered"),
    ({"file_limit": True}, "lowered"),
    ({"depth": True}, "lowered"),
    ({"readers": True}, "lowered"),
    ({"file_limit": 2.5}, "integers"),
    ({"readers": 1.5}, "integers"),
    ({"depth": 8.0}, "integers"),
    ({"page_size": 10.5}, "integers"),
    ({"text_file_bytes": 1024.0}, "integers"),
    ({"total_text_bytes": 4096.5}, "integers"),
    ({"searchers": 1}, "Unknown"),
    ({"_MAX_DIRECTORY_ENTRIES": 1}, "Unknown"),
    ({"_MAX_WATCHED_DIRECTORIES": 1}, "Unknown"),
    ({"_MAX_SEARCH_SECONDS": 1}, "Unknown"),
    ({"_MAX_SEARCH_CURSORS": 1}, "Unknown"),
    ({"_SEARCH_CURSOR_TTL": 1}, "Unknown"),
    ({"_SEARCH_BATCH_ROWS": 1}, "Unknown"),
    ({"_SEARCH_SLOTS": 8}, "Unknown"),
    ({"page_size": 101, "readers": 1}, "lowered"),
    ("file_limit", "Unknown"),
    ([("file_limit", 1)], "Unknown"),
])
def test_declared_limits_are_only_lowerable_and_no_undeclared_bound_is_configurable(tmp_path, limits, reason):
    with pytest.raises(ValueError, match=reason):
        _index(tmp_path, limits=limits)


def test_declared_limits_accept_their_own_ceiling_and_a_lowered_value(tmp_path):
    at_ceiling = _index(tmp_path / "ceiling", limits={
        "file_limit": 10_000, "text_file_bytes": 1024 * 1024, "total_text_bytes": 128 * 1024 * 1024,
        "depth": 32, "readers": 2, "slice_seconds": 30.0, "page_size": 100,
    })
    lowered = _index(tmp_path / "lowered", limits={"file_limit": 1, "page_size": 1, "readers": 1, "slice_seconds": 0.5})

    assert at_ceiling._limits == {
        "file_limit": 10_000, "text_file_bytes": 1024 * 1024, "total_text_bytes": 128 * 1024 * 1024,
        "depth": 32, "readers": 2, "slice_seconds": 30.0, "page_size": 100,
    }
    assert lowered._limits["file_limit"] == 1 and lowered._limits["page_size"] == 1
    assert lowered._limits["readers"] == 1 and lowered._limits["slice_seconds"] == 0.5
    assert lowered._reader_slots._value == 1
    assert lowered._search_slots._value == 2


def test_lowering_a_limit_never_moves_the_ceiling_for_another_instance(tmp_path):
    _index(tmp_path / "one", limits={"page_size": 1, "file_limit": 1, "readers": 1})

    assert _index(tmp_path / "two")._limits["page_size"] == 100
    assert _index(tmp_path / "two")._limits["file_limit"] == 10_000
    assert _index(tmp_path / "two")._limits["readers"] == 2
    with pytest.raises(ValueError, match="lowered"):
        _index(tmp_path / "three", limits={"page_size": 101})
    with pytest.raises(ValueError, match="lowered"):
        _index(tmp_path / "four", limits={"readers": 3})


def test_search_time_budget_is_spent_before_any_root_is_touched(tmp_path):
    index = _index(tmp_path)
    never_registered = "f" * 32

    page = index.search("anything at all", [never_registered], _deadline=index._clock() - 1)

    assert page.results == ()
    assert page.complete is False
    assert page.stale_reason == "time_limit"
    assert page.next_cursor and len(page.next_cursor) <= 512

    # Resuming buys a fresh bounded slice, not a longer one, and still never
    # reports a scope it could not verify as a complete absence.
    resumed = index.search("anything at all", [never_registered], page.next_cursor)
    assert resumed.results == ()
    assert resumed.complete is False
    assert resumed.stale_reason == "root_unavailable"


def test_revocation_is_immediate_at_every_entry_point_without_waiting_for_a_scan(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    (selected / "note.txt").write_text("private authorised text", encoding="utf-8")
    index = _index(tmp_path)
    root = index.add_root(selected)
    assert [item.root_id for item in index.list_roots()] == [root.root_id]
    citation = Citation(root.root_id, "note.txt", 1, 23, 1_600_000_000_000_000_000, "0" * 64, "text")

    index.revoke_root(root.root_id)

    assert index.list_roots() == ()
    page = index.search("private authorised", [root.root_id])
    assert page.results == ()
    assert page.complete is False
    assert page.stale_reason == "root_unavailable"
    with pytest.raises(StaleCitation):
        index.root_path(root.root_id)
    with pytest.raises(StaleCitation):
        index.reconcile(root.root_id)
    with pytest.raises(StaleCitation):
        index.reconcile(root.root_id, "resume-token")
    with pytest.raises(StaleCitation):
        index.read_current(citation)
    with pytest.raises(StaleCitation):
        index.revoke_root(root.root_id)
    assert index._connection.execute(
        "SELECT revoked,current_generation FROM roots WHERE root_id=?", (root.root_id,)
    ).fetchone() == (1, None)
    assert index._watch_status.get(root.root_id) is None
    assert root.root_id not in index._watch_fds

    readded = index.add_root(selected)
    assert readded.root_id != root.root_id
    assert readded.generation == 0


@pytest.mark.parametrize("relative,escapes_root", [
    ("/etc/passwd", True),
    ("a/../../etc/passwd", True),
    ("../../etc/passwd", True),
    ("a\\b.txt", True),
    ("a\nb.txt", True),
    ("a\x00b.txt", True),
    ("\x01secret", True),
    (".ssh/id_rsa", True),
    (".aws/credentials", True),
    ("project/.env", True),
    ("secrets/tls.pem", True),
    ("a/./b.txt", False),
    ("a//b.txt", False),
    ("C:/Windows/win.ini", False),
    (".", False),
])
def test_a_citation_cannot_widen_its_own_path_before_the_root_is_resolved(tmp_path, relative, escapes_root):
    selected = tmp_path / "Documents"
    selected.mkdir()
    index = _index(tmp_path)
    root = index.add_root(selected)
    citation = Citation(root.root_id, relative, 1, 1, 1, "0" * 64, "text")

    with pytest.raises(StaleCitation) as refused:
        index.read_current(citation)

    if escapes_root:
        assert "outside the approved index policy" in str(refused.value)
    else:
        assert "outside the approved index policy" not in str(refused.value)


def test_text_citations_recheck_bytes_while_metadata_citations_only_recheck_stat_identity(tmp_path):
    import li.file_manifest as manifest_module

    selected = tmp_path / "Documents"
    selected.mkdir()
    text_file = selected / "note.txt"
    text_file.write_bytes(b"sixteen bytes!!!!")
    binary_file = selected / "blob.bin"
    binary_file.write_bytes(b"AB\x00\xff\xfe\x01\x02")

    index = _index(tmp_path)
    root_id = index.add_root(selected).root_id

    def indexed(path, name):
        fd = os.open(str(path), os.O_RDONLY)
        try:
            info = os.fstat(fd)
            row = index._index_open_file(root_id, 1, name, fd, info, 0, set())
            return info, row
        finally:
            os.close(fd)

    text_stat, text_row = indexed(text_file, "note.txt")
    binary_stat, binary_row = indexed(binary_file, "blob.bin")
    assert text_row[6] == "text" and text_row[5] == hashlib.sha256(b"sixteen bytes!!!!").hexdigest()
    assert binary_row[6] == "metadata"
    assert binary_row[5] == manifest_module._metadata_digest("blob.bin", binary_stat)
    assert binary_row[7] is None

    same_size = b"seventeen bytes!!"
    assert len(same_size) == len(b"sixteen bytes!!!!")
    text_file.write_bytes(same_size)
    os.utime(text_file, ns=(text_stat.st_atime_ns, text_stat.st_mtime_ns))
    moved_text_stat, moved_text_row = indexed(text_file, "note.txt")
    assert moved_text_stat.st_size == text_stat.st_size
    assert moved_text_stat.st_mtime_ns == text_stat.st_mtime_ns
    assert moved_text_row[5] != text_row[5]

    replacement = b"CD\x00\xfe\xff\x01\x02"
    assert len(replacement) == len(b"AB\x00\xff\xfe\x01\x02")
    binary_file.write_bytes(replacement)
    os.utime(binary_file, ns=(binary_stat.st_atime_ns, binary_stat.st_mtime_ns))
    moved_binary_stat, moved_binary_row = indexed(binary_file, "blob.bin")
    assert manifest_module._stat_signature(moved_binary_stat) == manifest_module._stat_signature(binary_stat)
    assert moved_binary_row[5] == binary_row[5]
    assert hashlib.sha256(replacement).hexdigest() != hashlib.sha256(b"AB\x00\xff\xfe\x01\x02").hexdigest()


def test_search_cursor_table_is_bounded_and_bound_to_its_query_and_roots(tmp_path):
    selected = tmp_path / "Documents"
    selected.mkdir()
    index = _index(tmp_path)
    root = index.add_root(selected)
    import li.file_manifest as manifest_module

    tokens = [index._store_search_cursor("%064x" % number, [root.root_id], positions={}, done=set(),
                                         generations={}, resume={}) for number in range(300)]

    assert len(index._search_cursors) == manifest_module._MAX_SEARCH_CURSORS
    assert len(tokens[0]) <= 512
    with pytest.raises(StaleCursor, match="expired or unknown"):
        index._load_search_cursor(tokens[0], "%064x" % 0, [root.root_id])
    assert index._load_search_cursor(tokens[-1], "%064x" % 299, [root.root_id])

    with pytest.raises(StaleCursor, match="does not match this query"):
        index._load_search_cursor(tokens[-1], "%064x" % 0, [root.root_id])
    with pytest.raises(StaleCursor, match="does not match this query"):
        index._load_search_cursor(tokens[-1], "%064x" % 299, ["another-root"])
    with pytest.raises(StaleCursor, match="invalid"):
        index._load_search_cursor("x" * 600, "%064x" % 299, [root.root_id])
    with pytest.raises(StaleCursor, match="invalid"):
        index._load_search_cursor("", "%064x" % 299, [root.root_id])

    frozen = [0.0]
    index._clock = lambda: frozen[0]
    live = index._store_search_cursor("%064x" % 7, [root.root_id], positions={}, done=set(), generations={}, resume={})
    assert index._load_search_cursor(live, "%064x" % 7, [root.root_id]) is not None
    frozen[0] = manifest_module._SEARCH_CURSOR_TTL + 1.0
    with pytest.raises(StaleCursor, match="expired or unknown"):
        index._load_search_cursor(live, "%064x" % 7, [root.root_id])
