"""Current-disk provenance for the bounded Factory Q-RAG bridge."""
from __future__ import annotations

import hashlib
from dataclasses import asdict
from pathlib import Path

import pytest


def _reply(path: Path) -> dict:
    return {"status": "OK", "truth": "INDEXED_HISTORICAL", "bound": {"cap": 64, "truncated": False}, "hits": [{
        "path": str(path), "record_id": "record-7", "generation_id": "gen-9",
        "match_reasons": ["exact_basename"],
    }]}


def test_exact_project_file_is_fresh_without_waiting_for_historical_index(tmp_path, monkeypatch):
    from li import qrag_client
    source = tmp_path / "runtime_settings.py"
    source.write_text("PORT = 8127\n")
    monkeypatch.setattr(qrag_client, "_http_json", lambda *a, **kw: pytest.fail("exact current file must not wait for historical search"))
    first = qrag_client.discover("runtime_settings.py", tmp_path)
    assert [hit.path for hit in first.hits] == [str(source)]
    assert first.qrag_ready is None and first.qrag_outcome == "not_checked"
    assert first.live_search_bound["mode"] == "exact_project_file_only"
    assert first.live_search_bound["complete"] is False
    source.write_text("PORT = 8128\n")
    second = qrag_client.discover("runtime_settings.py", tmp_path)
    assert second.hits[0].sha256 == hashlib.sha256(source.read_bytes()).hexdigest()
    assert first.hits[0].sha256 != second.hits[0].sha256


def test_missing_exact_project_file_still_uses_discovery(tmp_path, monkeypatch):
    from li import qrag_client
    calls = []
    monkeypatch.setattr(qrag_client, "_http_json", lambda *a, **kw: (calls.append(a) or (200, {"ready": False})))
    result = qrag_client.discover("missing.py", tmp_path)
    assert calls and result.truth == "NOT_CHECKED" and not result.hits


@pytest.mark.parametrize("backend", ["live", "manifest"])
def test_exact_filename_discovery_does_not_match_extension_or_parent_path(tmp_path, monkeypatch, backend):
    from li import qrag_client
    project = tmp_path / "python_project"
    project.mkdir()
    target = project / "runtime_settings.py"
    target.write_text("PORT = 8127\n")
    unrelated = project / "notes.md"
    unrelated.write_text("unrelated documentation\n")
    other_python = project / "other.py"
    other_python.write_text("VALUE = 1\n")
    if backend == "manifest":
        manifest = tmp_path / "paths.txt"
        manifest.write_text("\n".join(map(str, [unrelated, other_python, target])))
        monkeypatch.setattr(qrag_client, "_manifest_locator", lambda _: (manifest, tmp_path / "missing-note.md"))
        hits, _, _, _ = qrag_client._manifest_search("runtime_settings.py", (project,), project)
    else:
        hits, _ = qrag_client._live_search("runtime_settings.py", (project,), project)
    assert [Path(hit.path).name for hit in hits] == ["runtime_settings.py"]


def test_qrag_hit_is_reverified_against_current_bytes_and_is_json_serializable(tmp_path, monkeypatch):
    from li import qrag_client

    source = tmp_path / "current.md"
    source.write_text("alpha\nneedle now\nomega\n", encoding="utf-8")
    calls = []

    def fake_http(method, url, payload=None):
        calls.append((method, url, payload))
        if url.endswith("/health/ready"):
            return 200, {"ready": True, "generation_id": "gen-9"}
        return 200, _reply(source)

    monkeypatch.setattr(qrag_client, "_http_json", fake_http)
    result = qrag_client.discover("needle", tmp_path)

    assert result.truth == "CONFIRMED"
    assert result.hits[0].sha256 == hashlib.sha256(source.read_bytes()).hexdigest()
    assert result.hits[0].byte_size == source.stat().st_size
    assert (result.hits[0].line_start, result.hits[0].line_end) == (2, 2)
    assert result.hits[0].excerpt == "needle now"
    assert result.hits[0].record_id == "record-7"
    assert result.hits[0].generation_id == "gen-9"
    assert calls[0] == ("GET", qrag_client.READY_URL, None)
    assert calls[1][0:2] == ("POST", qrag_client.SEARCH_URL)
    assert calls[1][2] == {"query": "needle", "mode": "deterministic_only", "format": "json", "limit": 5, "candidate_cap": 64}
    assert asdict(result)["hits"][0]["path"] == str(source.resolve())


def test_http_json_uses_windows_loopback_bridge_when_wsl_localhost_isolated(monkeypatch):
    """The installed WSL terminal must still reach the Windows-loopback Q-RAG service."""
    from urllib import error
    from li import qrag_client

    monkeypatch.setattr(qrag_client.request, "urlopen", lambda *_args, **_kwargs: (_ for _ in ()).throw(error.URLError("isolated")))
    calls = []
    monkeypatch.setattr(qrag_client, "_windows_loopback_json", lambda method, url, data: (calls.append((method, url, data)) or (200, {"ready": True})))

    assert qrag_client._http_json("GET", qrag_client.READY_URL) == (200, {"ready": True})
    assert calls == [("GET", qrag_client.READY_URL, None)]


def test_search_bridge_allows_measured_five_second_no_match(monkeypatch, tmp_path):
    from li import qrag_client
    from types import SimpleNamespace
    curl = tmp_path / "curl.exe"
    curl.touch()
    monkeypatch.setattr(qrag_client, "_WINDOWS_CURL", curl)
    def run(command, **kwargs):
        budget = float(command[command.index("--max-time") + 1])
        assert 5 < budget <= 15
        assert budget < kwargs["timeout"] <= 16
        return SimpleNamespace(returncode=0, stdout=b'{"status":"NO_SUFFICIENT_MATCH"}\n200')
    monkeypatch.setattr(qrag_client.subprocess, "run", run)
    assert qrag_client._windows_loopback_json("POST", qrag_client.SEARCH_URL, b'{}') == (200, {"status": "NO_SUFFICIENT_MATCH"})


def test_health_bridge_tolerates_windows_process_startup_under_load(monkeypatch, tmp_path):
    from li import qrag_client
    from types import SimpleNamespace
    curl = tmp_path / "curl.exe"
    curl.touch()
    monkeypatch.setattr(qrag_client, "_WINDOWS_CURL", curl)
    def run(command, **kwargs):
        assert 3 <= float(command[command.index("--max-time") + 1]) <= 5
        return SimpleNamespace(returncode=0, stdout=b'{"ready":true}\n200')
    monkeypatch.setattr(qrag_client.subprocess, "run", run)
    assert qrag_client._windows_loopback_json("GET", qrag_client.READY_URL, None) == (200, {"ready": True})


def test_changed_qrag_path_is_not_cited_from_historical_response(tmp_path, monkeypatch):
    from li import qrag_client

    source = tmp_path / "changed.md"
    source.write_text("old payload\n", encoding="utf-8", newline="\n")

    def fake_http(method, url, payload=None):
        if url.endswith("ready"):
            return 200, {"ready": True}
        source.write_text("new payload needle\n", encoding="utf-8", newline="\n")
        return 200, _reply(source)

    monkeypatch.setattr(qrag_client, "_http_json", fake_http)
    result = qrag_client.discover("needle", tmp_path)

    assert result.truth == "CONFIRMED"
    assert result.hits[0].excerpt == "new payload needle"
    assert result.hits[0].sha256 == hashlib.sha256(b"new payload needle\n").hexdigest()


def test_unready_qrag_uses_bounded_current_manifest_then_reports_confirmed(tmp_path, monkeypatch):
    from li import qrag_client

    source = tmp_path / "needle_artifact.txt"
    source.write_text("manifest needle\n", encoding="utf-8")
    paths = tmp_path / ".MANIFEST.paths.txt"
    paths.write_text(str(source) + "\n", encoding="utf-8")
    note = tmp_path / ".MANIFEST.md"
    note.write_text("**Generated:** 2026-09-04 01:02:03 local\n", encoding="utf-8")
    monkeypatch.setattr(qrag_client, "_http_json", lambda *_args: (503, {"ready": False}))
    monkeypatch.setattr(qrag_client, "_manifest_locator", lambda _root: (paths, note))

    result = qrag_client.discover("needle", tmp_path)

    assert result.truth == "CONFIRMED"
    assert result.qrag_outcome == "unavailable"
    assert result.manifest_bound["rows_examined"] == 1
    assert result.hits[0].source == "manifest_current"


def test_unavailable_qrag_with_no_current_match_is_not_checked_not_absent(tmp_path, monkeypatch):
    from li import qrag_client

    monkeypatch.setattr(qrag_client, "_http_json", lambda *_args: (_ for _ in ()).throw(OSError("offline")))
    result = qrag_client.discover("missing needle", tmp_path)

    assert result.truth == "NOT_CHECKED"
    assert result.status != "absent"
    assert "qrag_unavailable" in result.warnings


@pytest.mark.parametrize("description", ["api_key=abcdef", "bearer xxxxxxxxxxxxxxxxxxxxxxxx"])
def test_sensitive_queries_fail_closed_without_qrag_or_filesystem_search(tmp_path, monkeypatch, description):
    from li import qrag_client

    called = []
    monkeypatch.setattr(qrag_client, "_http_json", lambda *_args: called.append(True))
    result = qrag_client.discover(description, tmp_path)

    assert result.status == "policy_refused"
    assert result.truth == "NOT_CHECKED"
    assert called == []


def test_out_of_scope_and_symlink_qrag_hits_are_retained_stale_but_never_confirmed(tmp_path, monkeypatch):
    from li import qrag_client

    outside = tmp_path.parent / "outside.txt"
    outside.write_text("needle", encoding="utf-8")
    link = tmp_path / "escape.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")

    def fake_http(method, url, payload=None):
        return (200, {"ready": True}) if url.endswith("ready") else (200, _reply(link))

    monkeypatch.setattr(qrag_client, "_http_json", fake_http)
    result = qrag_client.discover("needle", tmp_path)

    assert result.truth == "NOT_CHECKED"
    assert result.skipped_hits[0].stale_status in {"symlink_refused", "outside_allowed_root"}
    assert result.skipped_hits[0].excerpt == ""


def test_secret_looking_qrag_path_is_refused_without_echoing_the_path(tmp_path, monkeypatch):
    from li import qrag_client

    secret = tmp_path / "secret_token.txt"
    secret.write_text("needle", encoding="utf-8")
    monkeypatch.setattr(qrag_client, "_http_json", lambda method, url, payload=None:
                        ((200, {"ready": True}) if url.endswith("ready") else (200, _reply(secret))))

    result = qrag_client.discover("needle", tmp_path)

    assert result.truth == "NOT_CHECKED"
    assert result.skipped_hits[0].stale_status == "policy_refused"
    assert "secret_token" not in result.skipped_hits[0].path


def test_live_tree_search_is_bounded_and_never_follows_secret_or_generated_paths(tmp_path, monkeypatch):
    from li import qrag_client

    (tmp_path / "good.py").write_text("needle\n", encoding="utf-8")
    (tmp_path / "secret_token.txt").write_text("needle\n", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "ignored.py").write_text("needle\n", encoding="utf-8")
    monkeypatch.setattr(qrag_client, "_http_json", lambda *_args: (503, {"ready": False}))

    result = qrag_client.discover("needle", tmp_path)

    assert result.truth == "CONFIRMED"
    assert [hit.path for hit in result.hits] == [str((tmp_path / "good.py").resolve())]
    assert result.live_search_bound["files_examined"] <= qrag_client.LIVE_FILE_CAP


def test_status_summary_excludes_queries_and_excerpts(tmp_path, monkeypatch):
    from li import qrag_client

    monkeypatch.setattr(qrag_client, "_http_json", lambda *_args: (503, {"ready": False}))
    qrag_client.discover("private phrase needle", tmp_path)
    summary = qrag_client.status()

    assert "private phrase" not in str(summary)
    assert "excerpt" not in summary


def test_status_performs_only_the_fixed_ready_probe_and_never_exposes_query(monkeypatch):
    from li import qrag_client

    calls = []
    monkeypatch.setattr(qrag_client, "_http_json", lambda method, url, payload=None: (calls.append((method, url, payload)) or (200, {"ready": True})))

    summary = qrag_client.status()

    assert calls == [("GET", qrag_client.READY_URL, None)]
    assert summary["qrag_ready"] is True
    assert "query" not in summary


def test_sensitive_query_refusal_never_echoes_the_query(tmp_path, monkeypatch):
    from li import qrag_client

    called = []
    monkeypatch.setattr(qrag_client, "_http_json", lambda *_args: called.append(True))
    result = qrag_client.discover("password=do-not-echo", tmp_path)

    assert result.query == "<policy-redacted>"
    assert "do-not-echo" not in str(result.to_dict())
    assert called == []


def test_secret_bearing_current_content_is_redacted_before_excerpt(tmp_path, monkeypatch):
    from li import qrag_client

    source = tmp_path / "normal-name.txt"
    source.write_text("api_key=do-not-return\nneedle\n", encoding="utf-8")
    monkeypatch.setattr(qrag_client, "_http_json", lambda method, url, payload=None:
                        ((200, {"ready": True}) if url.endswith("ready") else (200, _reply(source))))

    result = qrag_client.discover("needle", tmp_path)

    assert result.truth == "NOT_CHECKED"
    assert result.skipped_hits[0].path == "<policy-redacted>"
    assert result.skipped_hits[0].excerpt == ""
    assert "do-not-return" not in str(result.to_dict())


@pytest.mark.parametrize("path_name", ["missing_secret_token.txt", "outside_secret_token.txt"])
def test_sensitive_missing_or_outside_paths_are_redacted_before_path_emission(tmp_path, monkeypatch, path_name):
    from li import qrag_client

    target = tmp_path.parent / path_name
    if path_name.startswith("outside"):
        target.write_text("needle", encoding="utf-8")
    monkeypatch.setattr(qrag_client, "_http_json", lambda method, url, payload=None:
                        ((200, {"ready": True}) if url.endswith("ready") else (200, _reply(target))))

    result = qrag_client.discover("needle", tmp_path)

    assert result.skipped_hits[0].path == "<policy-redacted>"
    assert path_name not in str(result.to_dict())


def test_approved_root_must_be_a_safe_ancestor_and_becomes_search_root(tmp_path):
    from li import qrag_client

    project = tmp_path / "parent" / "project"
    project.mkdir(parents=True)
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    child = project / "child"
    child.mkdir()

    with pytest.raises(ValueError, match="ancestor"):
        qrag_client.discover("needle", project, sibling)
    with pytest.raises(ValueError, match="ancestor"):
        qrag_client.discover("needle", project, child)
    with pytest.raises(ValueError, match="too broad"):
        qrag_client.discover("needle", project, "/")


def test_windows_backslash_and_slash_drive_paths_convert_consistently():
    from li import qrag_client

    assert qrag_client._path_from_text(r"E:\python_gpu\local_ai_farm") == Path("/mnt/e/python_gpu/local_ai_farm")
    assert qrag_client._path_from_text("E:/python_gpu/local_ai_farm") == Path("/mnt/e/python_gpu/local_ai_farm")


def test_manifest_fallback_uses_injected_drive_manifest_and_reports_identity(tmp_path, monkeypatch):
    from li import qrag_client

    project = tmp_path / "drive" / "project"
    project.mkdir(parents=True)
    source = project / "needle_artifact.txt"
    source.write_text("needle", encoding="utf-8")
    manifest_root = tmp_path / "drive"
    paths = manifest_root / ".MANIFEST.paths.txt"
    note = manifest_root / ".MANIFEST.md"
    paths.write_text(str(source) + "\n", encoding="utf-8")
    note.write_text("**Generated:** 2026-09-04 01:02:03 local\n", encoding="utf-8")
    monkeypatch.setattr(qrag_client, "_http_json", lambda *_args: (503, {"ready": False}))
    monkeypatch.setattr(qrag_client, "_manifest_locator", lambda _root: (paths, note))

    result = qrag_client.discover("needle", project, manifest_root)

    assert result.hits[0].source == "manifest_current"
    assert result.live_search_root == str(manifest_root.resolve())
    assert result.manifest_bound["manifest_path"] == str(paths)
    assert result.manifest_bound["candidate_count"] == 1
    assert result.manifest_bound["identity"]["mtime_ns"] == paths.stat().st_mtime_ns


def test_manifest_identity_is_metadata_only_not_a_whole_manifest_read(tmp_path, monkeypatch):
    from li import qrag_client

    paths = tmp_path / ".MANIFEST.paths.txt"
    paths.write_text("one\ntwo\n", encoding="utf-8")
    monkeypatch.setattr(Path, "read_bytes", lambda _self: (_ for _ in ()).throw(AssertionError("whole manifest read")))

    identity = qrag_client._manifest_identity(paths)

    assert identity["available"] is True
    assert identity["mtime_ns"] == paths.stat().st_mtime_ns


def test_qrag_status_truth_bound_and_refused_evidence_are_preserved(tmp_path, monkeypatch):
    from li import qrag_client

    source = tmp_path / "current.txt"
    source.write_text("needle", encoding="utf-8")
    unsafe = tmp_path / "secret_token.txt"
    unsafe.write_text("needle", encoding="utf-8")
    payload = {"status": "OK", "truth": "INDEXED_HISTORICAL", "bound": {"cap": 64, "truncated": True}, "hits": [
        _reply(source)["hits"][0], _reply(unsafe)["hits"][0],
    ]}
    monkeypatch.setattr(qrag_client, "_http_json", lambda method, url, body=None:
                        ((200, {"ready": True}) if url.endswith("ready") else (200, payload)))

    result = qrag_client.discover("needle", tmp_path)

    assert result.truth == "CONFIRMED"
    assert result.qrag_status == "OK"
    assert result.qrag_truth == "INDEXED_HISTORICAL"
    assert result.qrag_bound == {"cap": 64, "truncated": True}
    assert result.skipped_hits[0].stale_status == "policy_refused"
    assert "secret_token" not in str(result.to_dict())


def test_live_search_counts_each_verified_file_bytes_once(tmp_path):
    from li import qrag_client

    source = tmp_path / "plain.txt"
    source.write_text("needle\n", encoding="utf-8")
    _hits, bound = qrag_client._live_search("needle", (tmp_path.resolve(),), tmp_path.resolve())

    assert bound["bytes_read"] == source.stat().st_size


def test_manifest_scans_noise_to_path_candidate_without_reading_every_row(tmp_path, monkeypatch):
    from li import qrag_client

    project = tmp_path / "drive" / "project"
    project.mkdir(parents=True)
    source = project / "needle_artifact.txt"
    source.write_text("needle\n", encoding="utf-8")
    drive_root = project.parent
    paths = drive_root / ".MANIFEST.paths.txt"
    note = drive_root / ".MANIFEST.md"
    paths.write_text("".join(f"{project / f'noise_{i}.txt'}\n" for i in range(70)) + str(source) + "\n", encoding="utf-8")
    note.write_text("**Generated:** 2026-09-04 01:02:03 local\n", encoding="utf-8")
    monkeypatch.setattr(qrag_client, "_http_json", lambda *_args: (503, {"ready": False}))
    monkeypatch.setattr(qrag_client, "_manifest_locator", lambda _root: (paths, note))

    result = qrag_client.discover("needle", project, drive_root)

    assert result.hits[0].source == "manifest_current"
    assert result.manifest_bound["rows_examined"] == 71
    assert result.manifest_bound["candidate_count"] == 1


@pytest.mark.parametrize("status,truth,bound", [
    ("UNKNOWN_SUCCESS", "INDEXED_HISTORICAL", {"cap": 64}),
    ("OK", "NOT_CHECKED", {"cap": 64}),
    ("OK", "INDEXED_HISTORICAL", "not-an-object"),
])
def test_only_documented_qrag_success_combination_can_validate_hits(tmp_path, monkeypatch, status, truth, bound):
    from li import qrag_client

    source = tmp_path / "candidate.data"
    source.write_text("needle", encoding="utf-8")
    payload = {"status": status, "truth": truth, "bound": bound, "hits": [_reply(source)["hits"][0]]}
    monkeypatch.setattr(qrag_client, "_http_json", lambda method, url, body=None:
                        ((200, {"ready": True}) if url.endswith("ready") else (200, payload)))

    result = qrag_client.discover("needle", tmp_path)

    assert result.truth == "NOT_CHECKED"
    assert result.qrag_outcome == "malformed"
    assert result.hits == ()


def test_qrag_path_only_match_has_no_unrelated_text_citation(tmp_path, monkeypatch):
    from li import qrag_client

    source = tmp_path / "needle_name.data"
    source.write_text("unrelated current line\n", encoding="utf-8")
    monkeypatch.setattr(qrag_client, "_http_json", lambda method, url, body=None:
                        ((200, {"ready": True}) if url.endswith("ready") else (200, _reply(source))))

    result = qrag_client.discover("needle", tmp_path)

    assert result.truth == "CONFIRMED"
    assert result.hits[0].line_start is None
    assert result.hits[0].line_end is None
    assert result.hits[0].excerpt == ""


def test_manifest_and_live_path_only_matches_have_no_unrelated_text_citation(tmp_path, monkeypatch):
    from li import qrag_client

    project = tmp_path / "drive" / "project"
    project.mkdir(parents=True)
    source = project / "needle_name.txt"
    source.write_text("unrelated current line\n", encoding="utf-8")
    drive_root = project.parent
    paths = drive_root / ".MANIFEST.paths.txt"
    note = drive_root / ".MANIFEST.md"
    paths.write_text(str(source) + "\n", encoding="utf-8")
    note.write_text("**Generated:** 2026-09-04 01:02:03 local\n", encoding="utf-8")
    monkeypatch.setattr(qrag_client, "_http_json", lambda *_args: (503, {"ready": False}))
    monkeypatch.setattr(qrag_client, "_manifest_locator", lambda _root: (paths, note))

    manifest = qrag_client.discover("needle", project, drive_root)
    live, _bound = qrag_client._live_search("needle", (project.resolve(),), project.resolve())

    assert manifest.hits[0].source == "manifest_current"
    assert manifest.hits[0].line_start is None and manifest.hits[0].excerpt == ""
    assert live[0].line_start is None and live[0].excerpt == ""


def test_outside_manifest_path_matches_do_not_consume_candidate_cap(tmp_path, monkeypatch):
    from li import qrag_client

    drive_root = tmp_path / "drive"
    project = drive_root / "project"
    project.mkdir(parents=True)
    source = project / "needle_in_project.txt"
    source.write_text("needle\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    paths = drive_root / ".MANIFEST.paths.txt"
    note = drive_root / ".MANIFEST.md"
    paths.write_text("".join(str(outside / f"needle_{i}.txt") + "\n" for i in range(65)) + str(source) + "\n", encoding="utf-8")
    note.write_text("**Generated:** 2026-09-04 01:02:03 local\n", encoding="utf-8")
    monkeypatch.setattr(qrag_client, "_http_json", lambda *_args: (503, {"ready": False}))
    monkeypatch.setattr(qrag_client, "_manifest_locator", lambda _root: (paths, note))

    result = qrag_client.discover("needle", project, drive_root)

    assert result.hits[0].source == "manifest_current"
    assert result.manifest_bound["candidate_count"] == 1
    assert result.manifest_bound["outside_skipped"] == 65


@pytest.mark.parametrize("status", ["NO_SUFFICIENT_MATCH", "NO_MATCH"])
def test_documented_qrag_no_match_is_not_malformed_or_confirmed(tmp_path, monkeypatch, status):
    from li import qrag_client

    payload = {"status": status, "truth": "NOT_CHECKED", "bound": {"cap": 64}, "hits": []}
    monkeypatch.setattr(qrag_client, "_http_json", lambda method, url, body=None:
                        ((200, {"ready": True}) if url.endswith("ready") else (200, payload)))

    result = qrag_client.discover("needle", tmp_path)

    assert result.qrag_outcome == "no_match"
    assert result.truth == "NOT_CHECKED"
    assert result.hits == ()


def test_outside_manifest_filter_is_lexical_before_any_filesystem_resolution(tmp_path, monkeypatch):
    from li import qrag_client

    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    paths = tmp_path / ".MANIFEST.paths.txt"
    note = tmp_path / ".MANIFEST.md"
    paths.write_text(str(outside / "needle.txt") + "\n", encoding="utf-8")
    note.write_text("**Generated:** 2026-09-04 01:02:03 local\n", encoding="utf-8")
    monkeypatch.setattr(qrag_client, "_manifest_locator", lambda _root: (paths, note))
    monkeypatch.setattr(Path, "resolve", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("outside row resolved")))

    hits, _skipped, bound, _generation = qrag_client._manifest_search("needle", (project,), project)

    assert hits == []
    assert bound["outside_skipped"] == 1
