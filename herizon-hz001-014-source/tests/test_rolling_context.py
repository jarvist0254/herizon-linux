import pytest
from pathlib import Path
from li.rolling_context import (
    RollingContextSession,
    compact_team_context,
    extract_stage_summary,
    get_latest_rolling_work_path,
    list_rolling_sessions,
    read_latest_rolling_work,
)


def test_rolling_context_session_init_and_stage_recording(tmp_path):
    session = RollingContextSession(session_id="test_session_1", root_dir=tmp_path)
    session.init_session(
        title="Test Session",
        query="Build a complete parser and test suite",
        recipe_id="crew-business",
        roles=["manager", "alpha", "alpha_review"],
        models=["coder-7b", "qwen35-4b", "gemma-4b"],
    )
    assert session.session_file.exists()
    assert session.summary_file.exists()
    assert session.global_latest_file.exists()
    assert "Build a complete parser and test suite" in session.session_file.read_text(encoding="utf-8")

    stage1_file = session.record_stage(
        index=0,
        stage_num=1,
        total_stages=3,
        role="manager",
        speaker="Herizon Manager",
        model="coder-7b",
        content="BOARD\nalpha: implement parser in parser.py\nalpha_review: critique parser.py\n",
    )
    assert stage1_file.exists()
    assert "stage_01_manager.md" in stage1_file.name
    content_rolling = session.session_file.read_text(encoding="utf-8")
    assert "Stage 1/3: Herizon Manager (manager)" in content_rolling
    assert "BOARD" in content_rolling

    stage2_file = session.record_stage(
        index=1,
        stage_num=2,
        total_stages=3,
        role="alpha",
        speaker="Herizon Alpha",
        model="qwen35-4b",
        content="Here is the parser:\n```python\ndef parse(text):\n    return text.strip().split()\n```\n",
    )
    assert stage2_file.exists()
    assert "stage_02_alpha.md" in stage2_file.name
    latest_text = read_latest_rolling_work(root_dir=tmp_path)
    assert "Stage 2/3: Herizon Alpha (alpha)" in latest_text

    sessions = list_rolling_sessions(root_dir=tmp_path)
    assert len(sessions) >= 1
    assert sessions[0]["session_id"] == "test_session_1"
    assert sessions[0]["stages_completed"] == 2


def test_extract_stage_summary():
    mgr_text = "Hello the owner.\n\nBOARD\nalpha: implement lexer\nbeta: implement parser\ngamma: write tests\n"
    summary_mgr = extract_stage_summary("manager", "Herizon Manager", "coder-7b", mgr_text)
    assert "Board: alpha: implement lexer; beta: implement parser; gamma: write tests" in summary_mgr

    coder_text = "I have implemented the lexer module.\n\n```python\nclass Lexer:\n    pass\n```"
    summary_coder = extract_stage_summary("alpha", "Herizon Alpha", "qwen35-4b", coder_text)
    assert "I have implemented the lexer module." in summary_coder
    assert "class Lexer" not in summary_coder


def test_compact_team_context_under_and_over_budget(tmp_path):
    session = RollingContextSession(session_id="compact_test", root_dir=tmp_path)
    session.init_session("Test", "Do extreme work", "crew-business", ["manager", "alpha", "alpha_review", "beta", "beta_review"])

    # Record 4 stages
    session.record_stage(0, 1, 5, "manager", "Herizon Manager", "coder-7b", "BOARD\nalpha: write part A\nbeta: write part B\n")
    session.record_stage(1, 2, 5, "alpha", "Herizon Alpha", "qwen35-4b", "Alpha long output " * 300)
    session.record_stage(2, 3, 5, "alpha_review", "Herizon Alpha Review", "gemma-4b", "Alpha Review critique " * 200)
    session.record_stage(3, 4, 5, "beta", "Herizon Beta", "polaris-4b", "Beta code output:\n```python\n" + ("x = 1\n" * 80) + "```\n")

    def mock_counter(text: str) -> int:
        return max(1, len(text.split()))

    # Case 1: Under budget
    text, was_compacted, saved = compact_team_context(
        stage_records=session.stage_records,
        current_index=4,
        current_role="beta_review",
        current_speaker="Herizon Beta Review",
        target_budget=100000,
        count_fn=mock_counter,
        session=session,
    )
    assert not was_compacted
    assert saved == 0

    # Case 2: Over budget - compaction triggers
    target_budget = 400
    text, was_compacted, saved = compact_team_context(
        stage_records=session.stage_records,
        current_index=4,
        current_role="beta_review",
        current_speaker="Herizon Beta Review",
        target_budget=target_budget,
        count_fn=mock_counter,
        session=session,
    )
    assert was_compacted
    assert saved > 0
    assert mock_counter(text) <= target_budget
    assert "rolling_work.md" in text
    assert "Immediate Handoff Artifact" in text or "Immediate Handoff" in text
