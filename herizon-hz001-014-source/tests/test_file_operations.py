from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest


def _service(tmp_path):
    from li.file_operations import FileOperationService
    root = tmp_path / "project"
    root.mkdir()
    return FileOperationService([root], state_root=tmp_path / "state"), root


def test_create_amend_restore_are_atomic_and_receipted(tmp_path):
    service, root = _service(tmp_path)
    made = service.create("new.txt", "one\n")
    assert (root / "new.txt").read_text() == "one\n"
    changed = service.amend("new.txt", "one", "two", expected_hash=made.after_hash)
    assert changed.before_hash == made.after_hash and changed.checkpoint_id
    restored = service.restore("new.txt", changed.checkpoint_id, expected_hash=changed.after_hash)
    assert (root / "new.txt").read_text() == "one\n"
    assert restored.after_hash == made.after_hash


def test_refusals_and_failed_replace_leave_no_partial_file(tmp_path, monkeypatch):
    service, root = _service(tmp_path)
    (root / "existing.txt").write_text("old", encoding="utf-8")
    with pytest.raises(FileExistsError):
        service.create("existing.txt", "new")
    with pytest.raises(ValueError):
        service.create("secret_token.txt", "new")
    before = (root / "existing.txt").read_bytes()
    monkeypatch.setattr(service, "_replace", lambda *_args: (_ for _ in ()).throw(OSError("forced")))
    with pytest.raises(OSError):
        service.amend("existing.txt", "old", "new")
    assert (root / "existing.txt").read_bytes() == before
    assert not list(root.glob(".file-operation-*"))


def test_find_and_audit_are_bounded_and_non_mutating(tmp_path):
    service, root = _service(tmp_path)
    file = root / "needle.txt"
    file.write_text("needle\n", encoding="utf-8")
    found = service.find("needle", max_files=1)
    audit = service.audit("needle.txt")
    assert found.truth == "CONFIRMED" and found.hits[0]["sha256"] == hashlib.sha256(file.read_bytes()).hexdigest()
    assert audit.before_hash == audit.after_hash


def test_symlink_escape_and_hash_guard_are_refused(tmp_path):
    service, root = _service(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    link = root / "escape.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError):
        service.amend("escape.txt", "x", "y")
    (root / "safe.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        service.amend("safe.txt", "x", "y", expected_hash="wrong")


def test_checkpoint_is_opaque_target_bound_and_audit_log_never_has_content(tmp_path):
    service, root = _service(tmp_path)
    (root / "one.txt").write_text("very-secret-old-value", encoding="utf-8")
    (root / "two.txt").write_text("two", encoding="utf-8")
    changed = service.amend("one.txt", "old", "new")
    assert changed.diff and "old" in changed.diff  # immediate caller gets a bounded diff
    with pytest.raises(ValueError):
        service.restore("two.txt", changed.checkpoint_id, expected_hash=hashlib.sha256(b"two").hexdigest())
    with pytest.raises(ValueError):
        service.restore("one.txt", "../" + changed.checkpoint_id, expected_hash=changed.after_hash)
    logged = service.audit_path.read_text(encoding="utf-8")
    assert "very-secret-old-value" not in logged and '"diff"' not in logged
    row = json.loads(logged.splitlines()[-1])
    assert row["checkpoint_id"] == changed.checkpoint_id and row["after_hash"] == changed.after_hash


def test_directory_audit_is_bounded_and_never_executes_files(tmp_path):
    service, root = _service(tmp_path)
    executable = root / "side_effect.py"
    executable.write_text("raise RuntimeError('must not execute')", encoding="utf-8")
    receipt = service.audit(".")
    assert receipt.operation == "audit"
    assert receipt.before_hash == receipt.after_hash
    assert receipt.tree_count == 1 and receipt.truth == "CONFIRMED"


def test_find_skips_protected_candidates_before_bounds_and_create_checks_size(tmp_path):
    service, root = _service(tmp_path)
    protected = root / ".git"
    protected.mkdir()
    for index in range(80):
        (protected / f"needle-{index}.txt").write_text("no", encoding="utf-8")
    (root / "needle.txt").write_text("yes", encoding="utf-8")
    found = service.find("needle", max_files=1)
    assert found.files_searched == 0 and not found.hits and found.truncated and found.omitted == 1
    with pytest.raises(ValueError):
        service.create("oversized.txt", "x" * (service.MAX_CONTENT_BYTES + 1))
    assert not (root / "oversized.txt").exists()


def test_injected_known_folder_desktop_is_explicit_and_redirectable(tmp_path):
    from li.file_operations import FileOperationService

    desktop = tmp_path / "redirected-desktop"; desktop.mkdir()
    state = tmp_path / "state"
    adapter = type("Desktop", (), {"desktop": lambda self: desktop})()
    project = tmp_path / "project"; project.mkdir()
    service = FileOperationService([project], state_root=state, desktop_adapter=adapter)
    made = service.create("note.txt", "x", desktop=True)
    assert made.after_hash and (desktop / "note.txt").read_text() == "x"


def test_safe_root_allows_unsupported_mount_check_without_weakening_windows_policy(tmp_path, monkeypatch):
    from li.file_operations import FileOperationService

    root = tmp_path / "project"; root.mkdir()
    def unsupported_mount(_path):
        raise NotImplementedError("Path.is_mount() is unsupported on this system")
    monkeypatch.setattr(Path, "is_mount", unsupported_mount)

    service = FileOperationService([root], state_root=tmp_path / "state")
    assert service.roots == (root.resolve(),)
    with pytest.raises(ValueError, match="protected or too broad"):
        FileOperationService([r"C:\Windows"], state_root=tmp_path / "windows-state")
    with pytest.raises(ValueError, match="protected or too broad"):
        FileOperationService(["C:/"], state_root=tmp_path / "drive-state")


def test_oversized_existing_file_is_refused_before_content_read(tmp_path, monkeypatch):
    service, root = _service(tmp_path)
    target = root / "large.txt"; target.write_bytes(b"x" * 10)
    service.MAX_CONTENT_BYTES = 4
    monkeypatch.setattr(Path, "read_bytes", lambda _self: (_ for _ in ()).throw(AssertionError("must not read")))
    with pytest.raises(ValueError, match="oversized"):
        service.amend("large.txt", "x", "y")


def test_find_bounds_visits_before_query_filtering_and_audit_hashes_bytes(tmp_path):
    service, root = _service(tmp_path)
    (root / "first.txt").write_text("ordinary", encoding="utf-8")
    (root / "needle.txt").write_text("needle", encoding="utf-8")
    found = service.find("needle", max_files=1)
    assert found.hits == () and found.truncated and found.visited == 1 and found.files_searched == 0
    receipt = service.audit(".")
    assert receipt.before_hash == receipt.after_hash and receipt.truth == "CONFIRMED"


def test_checkpoint_metadata_is_bound_to_content_addressed_identity(tmp_path):
    service, root = _service(tmp_path)
    (root / "x.txt").write_text("one", encoding="utf-8")
    first = service.amend("x.txt", "one", "two")
    second = service.amend("x.txt", "two", "three")
    (service.checkpoints / (first.checkpoint_id + ".json")).write_bytes((service.checkpoints / (second.checkpoint_id + ".json")).read_bytes())
    (service.checkpoints / (first.checkpoint_id + ".bin")).write_bytes((service.checkpoints / (second.checkpoint_id + ".bin")).read_bytes())
    with pytest.raises(ValueError, match="invalid checkpoint"):
        service.restore("x.txt", first.checkpoint_id, expected_hash=second.after_hash)


def test_read_returns_text_excerpt(tmp_path):
    service, root = _service(tmp_path)
    (root / "note.txt").write_text("hello from disk", encoding="utf-8")
    found = service.read("note.txt")
    assert found.truth == "CONFIRMED" and "hello from disk" in found.content


def test_wsl_desktop_maps_windows_profile_without_reading_env(tmp_path, monkeypatch):
    from pathlib import Path
    from li.file_operations import DesktopUnavailable, windows_desktop_from_wsl
    users = tmp_path / "Users"
    desktop = users / "user" / "Desktop"
    desktop.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/home/user")))
    assert windows_desktop_from_wsl(users_root=users) == desktop
    with pytest.raises(DesktopUnavailable):
        windows_desktop_from_wsl(users_root=tmp_path / "missing")


def test_desktop_find_matches_names_first_and_includes_binary_pdfs(tmp_path):
    from li.file_operations import FileOperationService
    root = tmp_path / "project"; root.mkdir(); desktop = tmp_path / "desktop"; desktop.mkdir()
    for index in range(80):
        decoy = desktop / f"zz-decoy-{index:03d}"
        decoy.mkdir()
        (decoy / "noise.txt").write_text("no", encoding="utf-8")
    (desktop / "Resume_Jarvis.pdf").write_bytes(b"%PDF-1.4\0resume")
    resumes = desktop / "Resumes"; resumes.mkdir()
    (resumes / "old-resume.docx").write_bytes(b"PK\0docx")
    adapter = type("Desktop", (), {"desktop": lambda self: desktop})()
    service = FileOperationService([root], state_root=tmp_path / "state", desktop_adapter=adapter)
    found = service.find("resume", desktop=True, max_files=20)
    names = {Path(hit["path"]).name for hit in found.hits}
    assert "Resume_Jarvis.pdf" in names
    assert "old-resume.docx" in names
    assert found.truth == "CONFIRMED"


def test_desktop_find_uses_validated_adapter_root_and_audit_omits_unsafe_entries(tmp_path):
    from li.file_operations import FileOperationService
    root = tmp_path / "project"; root.mkdir(); desktop = tmp_path / "desktop"; desktop.mkdir()
    state = tmp_path / "state"; (desktop / "needle.txt").write_text("x", encoding="utf-8")
    adapter = type("Desktop", (), {"desktop": lambda self: desktop})()
    service = FileOperationService([root], state_root=state, desktop_adapter=adapter)
    assert service.find("needle", desktop=True).hits
    (root / ".git").mkdir(); (root / ".git" / "hidden.txt").write_text("x", encoding="utf-8")
    external = tmp_path / "external"; external.mkdir(); (external / "x.txt").write_text("x", encoding="utf-8")
    try: (root / "linked").symlink_to(external, target_is_directory=True)
    except OSError: pytest.skip("symlinks unavailable")
    audit = service.audit(".")
    assert audit.truth == "NOT_CHECKED" and audit.truncated and audit.omitted >= 2


def test_oversized_file_audit_is_structured_not_checked(tmp_path):
    service, root = _service(tmp_path)
    target = root / "large.txt"; target.write_bytes(b"x" * 10); service.MAX_CONTENT_BYTES = 4
    receipt = service.audit("large.txt")
    assert receipt.truth == "NOT_CHECKED" and receipt.truncated and receipt.omitted >= 1


def test_find_counts_directories_before_descent_and_cannot_reach_late_hit(tmp_path):
    service, root = _service(tmp_path)
    for index in range(180):
        (root / f"empty-{index:03d}").mkdir()
    (root / "zz-needle.txt").write_text("needle", encoding="utf-8")
    found = service.find("needle", max_files=1)
    assert found.hits == () and found.truncated and found.visited == 1
