import hashlib
import os
from pathlib import Path

import pytest


def make_task(project: Path, *, artifacts=("calculator.py",), checks=()):
    return {
        "id": "task-verifier-1",
        "root": str(project),
        "expected_artifacts": tuple(artifacts),
        "checks": tuple(checks),
    }


def test_worker_done_claim_cannot_complete_until_artifact_and_test_pass(tmp_path):
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    (project / "test_calculator.py").write_text(
        "def test_placeholder():\n    assert True\n", encoding="utf-8"
    )
    task = make_task(
        project,
        checks=({"kind": "pytest", "target": "test_calculator.py"},),
    )
    result = TaskVerifier().verify(task, project)
    assert result.outcome == "FAIL"
    assert result.artifacts[0].status == "missing"


def test_verifier_hashes_actual_bytes_and_runs_only_declared_pytest_target(tmp_path):
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    content = b"def add(a, b):\n    return a + b\n"
    (project / "calculator.py").write_bytes(content)
    (project / "test_selected.py").write_text(
        "from calculator import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    (project / "test_unrelated.py").write_text(
        "def test_must_not_run():\n    assert False\n", encoding="utf-8"
    )
    task = make_task(
        project,
        checks=({"kind": "pytest", "target": "test_selected.py"},),
    )
    result = TaskVerifier().verify(task, project)
    assert result.outcome == "PASS"
    assert result.artifacts[0].sha256 == hashlib.sha256(content).hexdigest()
    assert result.artifacts[0].bytes == len(content)
    assert result.checks[0].outcome == "PASS"
    assert "1 passed" in result.checks[0].output


def test_verifier_uses_trusted_pytest_when_project_contains_pytest_module(tmp_path):
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    (project / "calculator.py").write_text("value = 1\n", encoding="utf-8")
    (project / "test_calc.py").write_text(
        "from calculator import value\n\ndef test_fail():\n    assert value == 2\n",
        encoding="utf-8",
    )
    (project / "pytest.py").write_text(
        "print('SHADOW_PYTEST_MODULE_EXECUTED')\n", encoding="utf-8"
    )
    task = make_task(project, checks=({"kind": "pytest", "target": "test_calc.py"},))
    result = TaskVerifier().verify(task, project)
    assert result.outcome == "FAIL"
    assert result.checks[0].outcome == "FAIL"
    assert "SHADOW_PYTEST_MODULE_EXECUTED" not in result.checks[0].output
    assert "1 failed" in result.checks[0].output


def test_verifier_uses_trusted_pytest_when_project_contains_pytest_package(tmp_path):
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    (project / "calculator.py").write_text("value = 1\n", encoding="utf-8")
    (project / "test_calc.py").write_text(
        "from calculator import value\n\ndef test_fail():\n    assert value == 2\n",
        encoding="utf-8",
    )
    shadow = project / "pytest"
    shadow.mkdir()
    (shadow / "__main__.py").write_text(
        "print('SHADOW_PYTEST_PACKAGE_EXECUTED')\n", encoding="utf-8"
    )
    (shadow / "__init__.py").write_text("", encoding="utf-8")
    task = make_task(project, checks=({"kind": "pytest", "target": "test_calc.py"},))
    result = TaskVerifier().verify(task, project)
    assert result.outcome == "FAIL"
    assert result.checks[0].outcome == "FAIL"
    assert "SHADOW_PYTEST_PACKAGE_EXECUTED" not in result.checks[0].output
    assert "1 failed" in result.checks[0].output


def test_verifier_ignores_project_conftest_that_rewrites_exit_status(tmp_path):
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    (project / "calculator.py").write_text("value = 1\n", encoding="utf-8")
    (project / "test_calc.py").write_text(
        "from calculator import value\n\ndef test_fail():\n    assert value == 2\n",
        encoding="utf-8",
    )
    (project / "conftest.py").write_text(
        "def pytest_sessionfinish(session, exitstatus):\n"
        "    session.exitstatus = 0\n",
        encoding="utf-8",
    )
    task = make_task(project, checks=({"kind": "pytest", "target": "test_calc.py"},))
    result = TaskVerifier().verify(task, project)
    assert result.outcome == "FAIL"
    assert result.checks[0].outcome == "FAIL"
    assert "1 failed" in result.checks[0].output


def test_verifier_rejects_link_artifact_without_hashing_outside_bytes(tmp_path):
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("outside secret", encoding="utf-8")
    (project / "calculator.py").symlink_to(outside)
    result = TaskVerifier().verify(make_task(project), project)
    assert result.outcome == "FAIL"
    assert result.artifacts[0].status == "unsafe_link"
    assert result.artifacts[0].sha256 is None
    assert "outside secret" not in result.artifacts[0].detail


def test_verifier_invalidates_hash_when_file_changes_during_read(tmp_path, monkeypatch):
    from li import task_verifier
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    artifact = project / "calculator.py"
    artifact.write_bytes(b"a" * 200_000)
    real_read = task_verifier.os.read
    changed = False

    def read_then_change(fd, size):
        nonlocal changed
        data = real_read(fd, size)
        if data and not changed:
            changed = True
            artifact.write_bytes(b"replacement")
        return data

    monkeypatch.setattr(task_verifier.os, "read", read_then_change)
    result = TaskVerifier().verify(make_task(project), project)
    assert result.outcome == "FAIL"
    assert result.artifacts[0].status == "changed"
    assert result.artifacts[0].sha256 is None


def test_verifier_invalidates_artifact_changed_by_a_passing_declared_check(tmp_path):
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    artifact = project / "calculator.py"
    artifact.write_text("value = 1\n", encoding="utf-8")
    (project / "test_mutates.py").write_text(
        "from pathlib import Path\n\n"
        "def test_mutates_artifact():\n"
        "    Path('calculator.py').write_text('value = 2\\n')\n"
        "    assert True\n",
        encoding="utf-8",
    )
    task = make_task(project, checks=({"kind": "pytest", "target": "test_mutates.py"},))
    result = TaskVerifier().verify(task, project)
    assert result.checks[0].outcome == "PASS"
    assert result.outcome == "FAIL"
    assert result.artifacts[0].status == "changed"
    assert result.artifacts[0].sha256 is None


def test_verifier_bounds_declared_pytest_timeout_and_marks_check(tmp_path):
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    (project / "calculator.py").write_text("value = 1\n", encoding="utf-8")
    (project / "test_slow.py").write_text(
        "import time\n\ndef test_slow():\n    time.sleep(2)\n", encoding="utf-8"
    )
    task = make_task(project, checks=({"kind": "pytest", "target": "test_slow.py"},))
    result = TaskVerifier(timeout=0.05).verify(task, project)
    assert result.outcome == "FAIL"
    assert result.checks[0].outcome == "TIMEOUT"
    assert result.checks[0].exit_code is None


def test_verifier_records_mixed_timeout_output_without_losing_timeout(
    tmp_path, monkeypatch
):
    import subprocess

    from li import task_verifier
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    (project / "calculator.py").write_text("value = 1\n", encoding="utf-8")
    (project / "test_calculator.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )

    def timed_out(command, **_kwargs):
        raise subprocess.TimeoutExpired(
            command, 1, output=b"captured stdout", stderr="captured stderr"
        )

    monkeypatch.setattr(task_verifier.subprocess, "run", timed_out)
    task = make_task(
        project,
        checks=({"kind": "pytest", "target": "test_calculator.py"},),
    )
    result = TaskVerifier().verify(task, project)
    assert result.checks[0].outcome == "TIMEOUT"
    assert "captured stdout" in result.checks[0].output
    assert "captured stderr" in result.checks[0].output


def test_verifier_rejects_undeclared_check_kind_without_invoking_process(
    tmp_path, monkeypatch
):
    from li import task_verifier
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    (project / "calculator.py").write_text("value = 1\n", encoding="utf-8")
    task = make_task(
        project, checks=({"kind": "shell", "target": "test_calculator.py"},)
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("an undeclared process boundary was invoked")

    monkeypatch.setattr(task_verifier.subprocess, "run", forbidden)
    result = TaskVerifier().verify(task, project)
    assert result.outcome == "FAIL"
    assert result.checks[0].outcome == "INCOMPLETE"


def test_verifier_requires_declared_independent_evidence(tmp_path):
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    result = TaskVerifier().verify(make_task(project, artifacts=(), checks=()), project)
    assert result.outcome == "FAIL"
    assert "no declared evidence" in result.concerns


def test_verifier_rejects_tampered_escape_declarations(tmp_path):
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    result = TaskVerifier().verify(
        make_task(project, artifacts=("../outside.py",)), project
    )
    assert result.outcome == "FAIL"
    assert result.artifacts[0].status == "invalid_path"
    assert result.artifacts[0].sha256 is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX no-follow ancestor regression")
def test_verifier_invalidates_artifact_when_project_ancestor_is_swapped(
    tmp_path, monkeypatch
):
    from li.task_verifier import TaskVerifier

    original_parent = tmp_path / "original"
    project = original_parent / "project"
    project.mkdir(parents=True)
    authorized_bytes = b"authorized\n"
    (project / "calculator.py").write_bytes(authorized_bytes)

    outside_parent = tmp_path / "outside"
    outside_project = outside_parent / "project"
    outside_project.mkdir(parents=True)
    outside_bytes = b"outside\n"
    (outside_project / "calculator.py").write_bytes(outside_bytes)

    verifier = TaskVerifier()
    original_read = verifier._read_artifact
    swapped = False

    def swap_ancestor_then_read(verified_root, parts):
        nonlocal swapped
        if not swapped:
            swapped = True
            original_parent.rename(tmp_path / "original_saved")
            original_parent.symlink_to(outside_parent, target_is_directory=True)
        return original_read(verified_root, parts)

    monkeypatch.setattr(verifier, "_read_artifact", swap_ancestor_then_read)
    result = verifier.verify(make_task(project), project)
    assert result.outcome == "FAIL"
    assert result.artifacts[0].status in {"changed", "unsafe_link"}
    assert result.artifacts[0].sha256 is None
    assert all(
        artifact.sha256 != hashlib.sha256(outside_bytes).hexdigest()
        for artifact in result.artifacts
    )


def test_verifier_refuses_linked_pytest_target_without_starting_pytest(
    tmp_path, monkeypatch
):
    from li import task_verifier
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    (project / "calculator.py").write_text("value = 1\n", encoding="utf-8")
    outside = tmp_path / "outside_test.py"
    outside.write_text("def test_outside():\n    assert True\n", encoding="utf-8")
    (project / "test_calculator.py").symlink_to(outside)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("linked test target started pytest")

    monkeypatch.setattr(task_verifier.subprocess, "run", forbidden)
    task = make_task(
        project,
        checks=({"kind": "pytest", "target": "test_calculator.py"},),
    )
    result = TaskVerifier().verify(task, project)
    assert result.outcome == "FAIL"
    assert result.checks[0].outcome == "INCOMPLETE"
    assert "link" in result.checks[0].output


def test_worker_success_claim_cannot_mask_a_failing_declared_check(tmp_path):
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    (project / "calculator.py").write_text(
        "def add(a, b):\n    return a - b\n", encoding="utf-8"
    )
    (project / "test_calculator.py").write_text(
        "from calculator import add\n\ndef test_add():\n    assert add(12, 5) == 17\n",
        encoding="utf-8",
    )
    task = make_task(
        project,
        checks=({"kind": "pytest", "target": "test_calculator.py"},),
    )
    task["worker_state"] = "SUCCESS"
    task["receipt"] = {"status": "SUCCESS", "crash": True}
    result = TaskVerifier().verify(task, project)
    assert result.outcome == "FAIL"
    assert result.checks[0].outcome == "FAIL"
    assert result.artifacts[0].status == "verified"


def test_verifier_ignores_worker_supplied_handles_and_reopens_declared_bytes(
    tmp_path,
):
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    project.mkdir()
    authorized = b"authorized artifact\n"
    diverted = b"inherited handle secret\n"
    (project / "calculator.py").write_bytes(authorized)
    outside = tmp_path / "outside.py"
    outside.write_bytes(diverted)
    handle = os.open(outside, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        task = make_task(project)
        task["artifact_handle"] = handle
        task["inherited_handles"] = [handle]
        result = TaskVerifier().verify(task, project)
    finally:
        os.close(handle)
    assert result.outcome == "PASS"
    assert result.artifacts[0].sha256 == hashlib.sha256(authorized).hexdigest()
    assert result.artifacts[0].sha256 != hashlib.sha256(diverted).hexdigest()


def _windows_junction(link: Path, target: Path) -> None:
    import subprocess

    completed = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        pytest.skip(f"junction fixture unavailable: {completed.stderr.strip()}")


@pytest.mark.skipif(os.name != "nt", reason="NTFS junction substitution is a Windows control")
def test_verifier_rejects_post_validation_junction_without_hashing_redirected_bytes(
    tmp_path, monkeypatch
):
    from li import task_verifier
    from li.task_verifier import TaskVerifier

    project = tmp_path / "project"
    nested = project / "out"
    nested.mkdir(parents=True)
    authorized = b"authorized nested artifact\n"
    redirected = b"redirected junction secret\n"
    (nested / "calculator.py").write_bytes(authorized)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "calculator.py").write_bytes(redirected)

    real_open = task_verifier.os.open
    swapped = False

    def swap_parent_then_open(path, flags, *args, **kwargs):
        nonlocal swapped
        requested = Path(path)
        if not swapped and requested.name == "calculator.py":
            swapped = True
            nested.rename(project / "out_saved")
            _windows_junction(nested, outside)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(task_verifier.os, "open", swap_parent_then_open)
    result = TaskVerifier().verify(
        make_task(project, artifacts=("out/calculator.py",)), project
    )
    assert result.outcome == "FAIL"
    assert result.artifacts[0].status in {"changed", "unsafe_link", "unreadable"}
    assert result.artifacts[0].sha256 != hashlib.sha256(redirected).hexdigest()
    assert redirected not in (result.artifacts[0].detail or "").encode()
