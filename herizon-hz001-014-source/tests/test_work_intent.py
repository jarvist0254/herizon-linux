import pytest


@pytest.mark.parametrize("text,kind,root", [
    ("scan the entire project", "scan", None),
    ('scan the complete filesystem at "E:\\Projects"', "scan", "E:\\Projects"),
    ("set a goal: inspect this project for defects", "goal", None),
])
def test_clear_work_requests_become_scoped_intents(text, kind, root):
    from li.work_intent import parse_work_intent
    result = parse_work_intent(text)
    assert result["kind"] == kind and result["root"] == root


def test_filesystem_request_requires_scope_but_project_request_uses_selected_root():
    from li.work_intent import parse_work_intent
    assert parse_work_intent("scan the complete file system")["needs_root"] is True
    assert parse_work_intent("scan the project")["needs_root"] is False
    assert parse_work_intent("What does 'scan the entire project' mean?") is None
    assert parse_work_intent("Write a script to scan the project") is None
