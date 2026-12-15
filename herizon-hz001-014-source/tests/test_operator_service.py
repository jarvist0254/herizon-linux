from __future__ import annotations

from pathlib import Path
import hashlib

import pytest


def test_switch_releases_old_catalog_models_before_loading_and_preserves_unrelated(tmp_path):
    from li.operator_catalog import OperatorChoice
    from li.operator_service import LifecycleController
    def choice(number, tag):
        return OperatorChoice(number, "primary", "farm/" + tag, (tag,), tag, 8192, "ok", "e", (), "sealed", False, False, ("completion",))
    old, new = choice(2, "old"), choice(3, "new")
    resident, committed = {"old", "unrelated"}, []
    class Port:
        def tournament_pids(self): return ()
        def resident(self): return tuple(resident)
        def unload(self, tag, force=False): resident.remove(tag)
        def load(self, tag, num_ctx=None, force=False):
            assert "old" not in resident
            resident.add(tag)
    ctl = LifecycleController(Port(), tmp_path / "managed.json", choices=lambda: (old, new))
    result = ctl.switch(new, commit=lambda: committed.append("new"))
    assert result.status == "loaded"
    assert resident == {"new", "unrelated"}
    assert committed == ["new"]


def test_selection_resolves_unambiguous_friendly_alias_and_refuses_unavailable():
    from li.operator_catalog import OperatorChoice
    from li.operator_service import OperatorService
    auto = OperatorChoice(1, "primary", "farm/auto", (), "Auto - fastest qualified option", None, "ok", "e", "", "policy", True, False, ("completion",))
    qwen = OperatorChoice(2, "primary", "farm/qwen", ("qwen",), "Best Qwen", 8192, "ok", "e", "", "sealed", False, False, ("completion",))
    manual = OperatorChoice(101, "experimental", "farm/manual", (), "Manual Qwen", None, "unavailable", "reason", "", "measured", False, True, ("completion",), available=False)
    service = OperatorService(lambda: (auto, qwen, manual))
    assert service.resolve("best qwen").number == 2
    assert service.resolve("101").available is False
    assert service.resolve("does-not-exist") is None


def test_select_updates_model_and_context_in_one_settings_patch():
    from li.operator_catalog import OperatorChoice
    from li.operator_service import OperatorService
    choice = OperatorChoice(2, "primary", "farm/qwen", ("qwen",), "Best Qwen", 16384, "ok", "e", (), "sealed", False, False, ("completion",))
    calls = []
    settings = type("Settings", (), {"patch": lambda _self, value, *, available_routes: calls.append((value, tuple(available_routes))) or value})()
    selected = OperatorService(lambda: (choice,), settings=settings).select("2")
    assert selected is choice and calls == [({"default_model": "farm/qwen", "default_context": 16384}, ("farm/qwen",))]


def test_resolution_returns_ambiguous_friendly_candidates_and_exact_tag():
    from li.operator_catalog import OperatorChoice
    from li.operator_service import OperatorService
    a = OperatorChoice(2, "primary", "farm/a", ("tag:a",), "Coding Team Alpha", 8192, "ok", "e", (), "sealed", False, False, ("completion",))
    b = OperatorChoice(3, "primary", "farm/b", ("tag:b",), "Coding Team Beta", 8192, "ok", "e", (), "sealed", False, False, ("completion",))
    service = OperatorService(lambda: (a, b))
    outcome = service.resolve_result("coding team")
    assert outcome.kind == "ambiguous" and outcome.candidates == ("Coding Team Alpha", "Coding Team Beta")
    assert service.resolve("tag:b") is b


def test_residency_is_injected_and_recipe_requires_all_tags():
    from li.operator_catalog import OperatorChoice
    from li.operator_service import OperatorService
    auto = OperatorChoice(1, "primary", "farm/auto", (), "Auto - fastest qualified option", None, "ok", "e", (), "policy", True, False, ("completion",))
    recipe = OperatorChoice(3, "primary", "farm/recipe", ("a", "b"), "Coding team", 8192, "ok", "e", (), "weak", False, False, ("completion",))
    service = OperatorService(lambda: (auto, recipe), residency=lambda: ("a",))
    assert service.residency_for(auto) == "deferred"
    assert service.residency_for(recipe) == "partial"


def test_auto_load_is_deferred_and_multi_tag_load_is_verified_without_live_port(tmp_path):
    from li.operator_catalog import OperatorChoice
    from li.operator_service import LifecycleController
    auto = OperatorChoice(1, "primary", "farm/auto", (), "Auto", None, "ok", "e", (), "policy", True, False, ("completion",))
    recipe = OperatorChoice(3, "primary", "farm/team", ("a", "b"), "Team", 8192, "ok", "e", (), "weak", False, False, ("completion",))
    calls, resident = [], set()
    port = type("Port", (), {"load": lambda _s, tag, num_ctx=None, force=False: calls.append((tag, num_ctx, force)) or resident.add(tag), "unload": lambda _s, tag, force=False: resident.discard(tag), "resident": lambda _s: tuple(resident), "tournament_pids": lambda _s: ()})()
    ctl = LifecycleController(port, tmp_path / "managed.json")
    assert ctl.load(auto).status == "deferred" and calls == []
    receipt = ctl.load(recipe)
    assert receipt.status == "loaded" and receipt.tags == ("a", "b") and calls == [("a", 8192, False), ("b", 8192, False)]


def test_sequential_recipe_loads_only_the_first_tag(tmp_path):
    from li.operator_catalog import OperatorChoice
    from li.operator_service import LifecycleController
    crew = OperatorChoice(10, "experimental", "farm/experimental:business_crew",
                          ("mgr", "a", "b"), "Work crew", 32768, "ok", "e",
                          ("manager", "alpha", "beta"), "experimental", False, True,
                          ("completion",), residency="sequential")
    calls, resident = [], set()
    port = type("Port", (), {
        "load": lambda _s, tag, num_ctx=None, force=False: calls.append((tag, num_ctx, force)) or resident.add(tag),
        "unload": lambda _s, tag, force=False: resident.discard(tag),
        "resident": lambda _s: tuple(resident), "tournament_pids": lambda _s: ()})()
    receipt = LifecycleController(port, tmp_path / "managed.json").load(crew)
    assert receipt.status == "loaded"
    assert calls == [("mgr", 32768, False)]
    assert resident == {"mgr"}
    assert receipt.tags == ("mgr", "a", "b")


def test_load_then_raise_is_cleaned_and_cleanup_failure_is_reported(tmp_path):
    from li.operator_catalog import OperatorChoice
    from li.operator_service import LifecycleController
    choice = OperatorChoice(2, "primary", "farm/x", ("x",), "X", 8192, "ok", "e", (), "sealed", False, False, ("completion",))
    resident = set()
    class Port:
        def tournament_pids(self): return ()
        def resident(self): return tuple(resident)
        def load(self, tag, num_ctx=None, force=False): resident.add(tag); raise RuntimeError("after load")
        def unload(self, tag, force=False): raise RuntimeError("cleanup")
    receipt = LifecycleController(Port(), tmp_path / "managed.json").load(choice)
    assert receipt.status == "partial" and receipt.tags == ("x",) and receipt.cleanup_failed == ("x",)


def test_managed_unload_preserves_unmanaged_and_all_is_guarded(tmp_path):
    from li.operator_service import LifecycleController
    resident, calls = {"managed", "unmanaged"}, []
    class Port:
        def tournament_pids(self): return ("9",)
        def resident(self): return tuple(resident)
        def unload(self, tag, force=False): calls.append((tag, force)); resident.discard(tag)
        def release_all(self, force=False): calls.append(("ALL", force)); resident.clear()
    path = tmp_path / "managed.json"; path.write_text('{"version":1,"route":"farm/x","display_name":"X","tags":["managed"],"status":"loaded","timestamp":"2020-01-01T00:00:00+00:00"}')
    ctl = LifecycleController(Port(), path)
    assert ctl.unload().status == "refused" and not calls
    assert ctl.unload(force=True).status == "unloaded" and resident == {"unmanaged"} and not path.exists()
    assert ctl.unload(all=True, force=True).status == "unloaded" and resident == set() and calls[-1] == ("ALL", True)


def test_all_partial_reports_actual_resident_tags_and_stale_receipt_never_calls_port(tmp_path):
    from li.operator_catalog import OperatorChoice
    from li.operator_service import LifecycleController
    choice = OperatorChoice(2, "primary", "farm/x", ("x",), "X", 8192, "ok", "e", (), "sealed", False, False, ("completion",))
    calls=[]
    class Port:
        def tournament_pids(self): return ()
        def resident(self): return ("left",)
        def release_all(self, force=False): calls.append("all")
        def unload(self, tag, force=False): calls.append(tag)
    path=tmp_path/"managed.json"; path.write_text('{"version":1,"route":"farm/stale","display_name":"X","tags":["x"],"status":"loaded","timestamp":"2020-01-01T00:00:00+00:00"}')
    ctl=LifecycleController(Port(), path, choices=lambda: (choice,))
    assert ctl.read_managed().kind == "stale" and ctl.unload().status == "stale" and not calls
    assert ctl.unload(all=True).tags == ("left",) and calls == ["all"]


def test_unload_reports_already_absent_and_all_reports_prior_tags(tmp_path):
    from li.operator_service import LifecycleController
    resident, calls = {"a", "b"}, []
    class Port:
        def tournament_pids(self): return ()
        def resident(self): return tuple(resident)
        def unload(self, tag, force=False): calls.append(tag); resident.discard(tag)
        def release_all(self, force=False): calls.append("all"); resident.clear()
    path=tmp_path/"managed.json"; path.write_text('{"version":1,"route":"farm/x","display_name":"X","tags":["gone"],"status":"loaded","timestamp":"2020-01-01T00:00:00+00:00"}')
    ctl=LifecycleController(Port(), path)
    assert ctl.unload().status == "already-absent" and not calls and not path.exists()
    assert ctl.unload(all=True).tags == ("a", "b") and calls == ["all"]


def test_commit_follows_verified_write_and_failure_restores_prior_receipt(tmp_path):
    from li.operator_catalog import OperatorChoice
    from li.operator_service import LifecycleController
    choice=OperatorChoice(2,"primary","farm/x",("x",),"X",8192,"ok","e",(),"sealed",False,False,("completion",))
    path=tmp_path/"managed.json"; prior=b'{"prior":true}'; path.write_bytes(prior); resident=set()
    port=type("P",(),{"tournament_pids":lambda _s:(),"resident":lambda _s:tuple(resident),"load":lambda _s,t,num_ctx=None,force=False:resident.add(t),"unload":lambda _s,t,force=False:resident.discard(t)})()
    receipt=LifecycleController(port,path).load(choice, commit=lambda: (_ for _ in ()).throw(OSError("commit")))
    assert receipt.status == "partial" and path.read_bytes() == prior and resident == set()


def test_project_service_selects_path_or_id_and_durably_associates_active_conversation(tmp_path):
    from li.conversations import ConversationStore
    from li.operator_service import ActiveConversationStore, OperatorService
    from li.projects import ProjectStore

    first_root, second_root = tmp_path / "first", tmp_path / "second"
    first_root.mkdir(); second_root.mkdir()
    projects = ProjectStore(tmp_path / "projects.sqlite3")
    conversations = ConversationStore(tmp_path / "conversations.sqlite3")
    active = ActiveConversationStore(tmp_path / "active.txt")
    conversation = conversations.create("handoff")
    conversations.record_turn(conversation.id, "question", "answer", "model-a")
    conversations.record_turn(conversation.id, "question two", "answer two", "model-b")
    before_messages = [(row.role, row.content, row.model) for row in conversations.messages(conversation.id)]
    before_switches = [(row.source, row.target) for row in conversations.switches(conversation.id)]
    active.write(conversation.id, known_ids=(conversation.id,))
    service = OperatorService(lambda: (), project_store=projects, conversation_store=conversations,
                              active_conversations=active)

    by_path = service.project(str(first_root))
    assert by_path.kind == "selected" and by_path.project.name == "first"
    by_id = service.project(by_path.project.id)
    assert by_id.kind == "selected" and by_id.project.id == by_path.project.id
    assert projects.current().id == by_path.project.id
    assert projects.conversations(by_path.project.id) == [conversation.id]
    assert conversations.project_id(conversation.id) == by_path.project.id
    assert [(row.role, row.content, row.model) for row in conversations.messages(conversation.id)] == before_messages
    assert [(row.source, row.target) for row in conversations.switches(conversation.id)] == before_switches
    projects.close(); conversations._conn.close()

    with ProjectStore(tmp_path / "projects.sqlite3") as reopened_projects:
        reopened_conversations = ConversationStore(tmp_path / "conversations.sqlite3")
        assert reopened_projects.current().id == by_path.project.id
        assert reopened_projects.conversations(by_path.project.id) == [conversation.id]
        assert reopened_conversations.project_id(conversation.id) == by_path.project.id
        reopened_conversations._conn.close()


def test_project_service_reports_active_or_missing_and_refuses_unsafe_inputs_without_mutation(tmp_path):
    from li.conversations import ConversationStore
    from li.operator_service import ActiveConversationStore, OperatorService
    from li.projects import ProjectStore

    root = tmp_path / "safe"; root.mkdir()
    projects = ProjectStore(tmp_path / "projects.sqlite3")
    conversations = ConversationStore(tmp_path / "conversations.sqlite3")
    active = ActiveConversationStore(tmp_path / "active.txt")
    service = OperatorService(lambda: (), project_store=projects, conversation_store=conversations,
                              active_conversations=active)
    assert service.project().kind == "missing"
    unassociated = service.project(str(root))
    assert unassociated.kind == "selected" and unassociated.conversation_id is None
    assert projects.conversations(unassociated.project.id) == []
    original = projects.add_project(root, "safe", active=True)
    conversation = conversations.create("protected history")
    conversations.record_turn(conversation.id, "q", "a", "model-a")
    active.write(conversation.id, known_ids=(conversation.id,))
    messages = list(conversations.messages(conversation.id)); switches = list(conversations.switches(conversation.id))
    pointer_bytes = active.path.read_bytes()
    assert service.project().kind == "active"

    for unsafe in ("relative", str(tmp_path / "missing"), "/"):
        result = service.project(unsafe)
        assert result.kind == "refused"
        assert projects.current().id == original.id
        assert conversations.project_id(conversation.id) is None
        assert active.path.read_bytes() == pointer_bytes
        assert conversations.messages(conversation.id) == messages
        assert conversations.switches(conversation.id) == switches
    projects.close(); conversations._conn.close()


def test_active_conversation_pointer_is_atomic_and_validates_uuid_and_known_id(monkeypatch, tmp_path):
    from li import operator_service
    from li.operator_service import ActiveConversationStore

    pointer = ActiveConversationStore(tmp_path / "active.txt")
    first = "12345678-1234-4123-8123-123456789abc"
    second = "12345678-1234-4123-8123-123456789abd"
    assert pointer.read() is None
    pointer.path.write_text("corrupt\n", encoding="utf-8")
    assert pointer.read() is None
    pointer.write(first, known_ids=(first, second))
    before = pointer.path.read_bytes()
    with pytest.raises(ValueError):
        pointer.write("not-a-uuid", known_ids=(first, second))
    with pytest.raises(ValueError):
        pointer.write(second, known_ids=(first,))
    monkeypatch.setattr(operator_service.os, "replace", lambda *_a: (_ for _ in ()).throw(OSError("forced")))
    with pytest.raises(OSError):
        pointer.write(second, known_ids=(first, second))
    assert pointer.path.read_bytes() == before
    assert pointer.read() == first


def test_new_conversation_defaults_associates_current_project_and_summaries_preserve_history(tmp_path):
    from li.conversations import ConversationStore
    from li.operator_catalog import OperatorChoice
    from li.operator_service import ActiveConversationStore, OperatorService
    from li.projects import ProjectStore

    root = tmp_path / "project"; root.mkdir()
    projects = ProjectStore(tmp_path / "projects.sqlite3")
    project = projects.add_project(root, "Friendly project", active=True)
    conversations = ConversationStore(tmp_path / "conversations.sqlite3")
    old = conversations.create("old")
    conversations.associate_project(old.id, project.id)
    conversations.append_message(old.id, "assistant", "saved", "farm/qwen")
    conversations.record_switch(old.id, "farm/old", "farm/qwen")
    before_messages, before_switches = list(conversations.messages(old.id)), list(conversations.switches(old.id))
    active = ActiveConversationStore(tmp_path / "active.txt")
    active.write(old.id, known_ids=(old.id,))
    qwen = OperatorChoice(2, "primary", "farm/qwen", ("qwen:latest",), "Best Qwen", 8192,
                          "ok", "e", (), "sealed", False, False, ("completion",))
    service = OperatorService(lambda: (qwen,), project_store=projects, conversation_store=conversations,
                              active_conversations=active)

    created = service.new_conversation()
    assert created.kind == "selected" and created.conversation.title == "New conversation"
    assert created.project.id == project.id and active.read() == created.conversation.id
    assert projects.conversations(project.id) == [created.conversation.id]
    assert conversations.project_id(created.conversation.id) == project.id
    summary = next(item for item in service.conversation_summaries() if item.id == old.id)
    assert (summary.project_name, summary.project_id) == ("Friendly project", project.id)
    assert (summary.model_name, summary.model_raw, summary.model_status) == ("Best Qwen", "farm/qwen", "available")
    assert conversations.messages(old.id) == before_messages and conversations.switches(old.id) == before_switches
    projects.close(); conversations._conn.close()

    with ProjectStore(tmp_path / "projects.sqlite3") as reopened_projects:
        reopened_conversations = ConversationStore(tmp_path / "conversations.sqlite3")
        assert reopened_projects.conversations(project.id) == [created.conversation.id]
        assert reopened_conversations.project_id(created.conversation.id) == project.id
        reopened_conversations._conn.close()


def test_resume_restores_only_valid_project_and_available_model_without_history_mutation(tmp_path):
    from li.conversations import ConversationStore
    from li.operator_catalog import OperatorChoice
    from li.operator_service import ActiveConversationStore, OperatorService
    from li.projects import ProjectStore

    root = tmp_path / "project"; root.mkdir()
    projects = ProjectStore(tmp_path / "projects.sqlite3")
    project = projects.add_project(root, "Project", active=True)
    conversations = ConversationStore(tmp_path / "conversations.sqlite3")
    valid = conversations.create("valid")
    conversations.associate_project(valid.id, project.id)
    conversations.append_message(valid.id, "assistant", "answer", "farm/qwen")
    no_context = conversations.create("none")
    stale = conversations.create("stale")
    conversations.associate_project(stale.id, "missing-project")
    unavailable = conversations.create("unavailable")
    conversations.append_message(unavailable.id, "assistant", "answer", "farm/retired")
    unknown = conversations.create("unknown")
    conversations.append_message(unknown.id, "assistant", "answer", "farm/unknown")
    active = ActiveConversationStore(tmp_path / "active.txt")
    active.write(no_context.id, known_ids=(valid.id, no_context.id, stale.id, unavailable.id, unknown.id))
    settings_calls = []
    settings = type("Settings", (), {"patch": lambda _self, value, *, available_routes: settings_calls.append((value, available_routes)) or value})()
    qwen = OperatorChoice(2, "primary", "farm/qwen", ("qwen:latest",), "Best Qwen", 8192,
                          "ok", "e", (), "sealed", False, False, ("completion",))
    service = OperatorService(lambda: (qwen,), settings=settings, project_store=projects,
                              conversation_store=conversations, active_conversations=active)
    before_messages = {item.id: list(conversations.messages(item.id)) for item in (valid, no_context, stale, unavailable, unknown)}
    before_switches = {item.id: list(conversations.switches(item.id)) for item in (valid, no_context, stale, unavailable, unknown)}

    restored = service.resume(valid.id)
    assert restored.kind == "selected" and active.read() == valid.id and projects.current().id == project.id
    assert settings_calls == [({"default_model": "farm/qwen", "default_context": 8192}, ("farm/qwen",))]
    no_saved = service.resume(no_context.id)
    assert no_saved.kind == "partial" and "project=NOT_CHECKED" in no_saved.details and "model=NOT_CHECKED" in no_saved.details
    stale_result = service.resume(stale.id)
    assert stale_result.kind == "partial" and "project=NOT_CHECKED" in stale_result.details
    unavailable_result = service.resume(unavailable.id)
    assert unavailable_result.kind == "partial" and "model=NOT_CHECKED" in unavailable_result.details
    unknown_result = service.resume(unknown.id)
    assert unknown_result.kind == "partial" and "model=NOT_CHECKED" in unknown_result.details
    assert projects.current().id == project.id and len(settings_calls) == 1
    calls_before_refusal, pointer_before = list(settings_calls), active.path.read_bytes()
    refused = service.resume("12345678-1234-4123-8123-123456789abc")
    assert refused.kind == "refused" and settings_calls == calls_before_refusal and active.path.read_bytes() == pointer_before
    assert service.resume("not-a-uuid").kind == "refused"
    for item in (valid, no_context, stale, unavailable, unknown):
        assert conversations.messages(item.id) == before_messages[item.id]
        assert conversations.switches(item.id) == before_switches[item.id]
    projects.close(); conversations._conn.close()


def test_resume_pointer_replace_failure_preserves_project_and_settings(monkeypatch, tmp_path):
    from li import operator_service
    from li.conversations import ConversationStore
    from li.operator_service import ActiveConversationStore, OperatorService
    from li.projects import ProjectStore

    root = tmp_path / "project"; root.mkdir()
    projects = ProjectStore(tmp_path / "projects.sqlite3")
    original = projects.add_project(root, "Project", active=True)
    conversations = ConversationStore(tmp_path / "conversations.sqlite3")
    prior, target = conversations.create("prior"), conversations.create("target")
    active = ActiveConversationStore(tmp_path / "active.txt")
    active.write(prior.id, known_ids=(prior.id, target.id))
    pointer_before = active.path.read_bytes(); settings_calls = []
    settings = type("Settings", (), {"patch": lambda _self, value, *, available_routes: settings_calls.append(value) or value})()
    service = OperatorService(lambda: (), settings=settings, project_store=projects, conversation_store=conversations,
                              active_conversations=active)
    monkeypatch.setattr(operator_service.os, "replace", lambda *_a: (_ for _ in ()).throw(OSError("forced")))
    result = service.resume(target.id)
    assert result.kind == "partial" and "pointer=NOT_CHECKED" in result.details
    assert active.path.read_bytes() == pointer_before and projects.current().id == original.id and settings_calls == []
    projects.close(); conversations._conn.close()


def _find_service(tmp_path, discovery):
    from li.operator_service import OperatorService
    from li.projects import ProjectStore
    root = tmp_path / "project"; root.mkdir(exist_ok=True)
    projects = ProjectStore(tmp_path / "projects.sqlite3")
    project = projects.add_project(root, "Project", active=True)
    return OperatorService(lambda: (), project_store=projects, discovery=discovery), projects, project, root


def test_find_passes_exact_project_root_and_persists_only_current_confirmed_hit(tmp_path):
    from li.qrag_client import DiscoveryResult, QragHit
    source = tmp_path / "project" / "answer.py"
    source.parent.mkdir(); source.write_text("needle\n", encoding="utf-8")
    calls = []
    hit = QragHit(path=str(source), sha256=hashlib.sha256(source.read_bytes()).hexdigest(), line_start=1,
                  line_end=1, excerpt="needle", source="qrag_current")
    def discover(description, root):
        calls.append((description, root))
        return DiscoveryResult(query=description, status="confirmed", truth="CONFIRMED", hits=(hit,),
                               source_chain=("qrag_ready", "qrag_search"), qrag_ready=True, qrag_outcome="ok",
                               qrag_bound={"candidate_cap": 64})
    service, projects, project, root = _find_service(tmp_path, discover)
    result = service.find("needle")
    assert result.kind == "confirmed" and result.truth == "CONFIRMED" and result.hits == (hit,)
    assert calls == [("needle", str(root.resolve()))]
    assert result.source_chain == ("qrag_ready", "qrag_search") and result.qrag_bound == {"candidate_cap": 64}
    rows = projects.retrievals(project.id)
    assert len(rows) == 1 and rows[0]["source"] == "qrag_current" and rows[0]["verified_current"] == 1
    assert rows[0]["path"] == str(source) and rows[0]["content_hash"] == hit.sha256
    assert projects.refreshes(project.id)[0]["status"] == "complete"
    assert projects.refreshes(project.id)[0]["mode"] == "qrag_current"
    projects.close()
    with __import__("li.projects", fromlist=["ProjectStore"]).ProjectStore(tmp_path / "projects.sqlite3") as reopened:
        assert len(reopened.retrievals(project.id)) == 1


def test_find_fallback_truncation_persists_citation_but_records_partial_refresh(tmp_path):
    from li.qrag_client import DiscoveryResult, QragHit
    source = tmp_path / "project" / "answer.md"
    source.parent.mkdir(); source.write_text("needle\n", encoding="utf-8")
    hit = QragHit(path=str(source), sha256=hashlib.sha256(source.read_bytes()).hexdigest(), line_start=1,
                  line_end=1, excerpt="needle", source="manifest_current", generation_id="manifest-1")
    result = DiscoveryResult(query="needle", status="confirmed", truth="CONFIRMED", hits=(hit,),
                             source_chain=("qrag_ready", "manifest_current", "live_current"), qrag_ready=False,
                             qrag_outcome="unavailable", manifest_generation="manifest-1",
                             manifest_bound={"truncated": True, "rows_examined": 8},
                             live_search_bound={"truncated": False, "files_examined": 2})
    service, projects, project, _root = _find_service(tmp_path, lambda *_args: result)
    found = service.find("needle")
    assert found.kind == "confirmed" and found.truth == "PARTIAL" and found.truncated is True
    assert found.source_chain == result.source_chain and found.manifest_bound == result.manifest_bound
    assert len(projects.retrievals(project.id)) == 1
    refresh = projects.refreshes(project.id)[0]
    assert (refresh["status"], refresh["truth"], refresh["complete"]) == ("incomplete", "PARTIAL", 0)
    assert refresh["mode"] == "manifest_then_live"
    projects.close()


def test_discovery_mode_prefers_actual_manifest_live_fallback_over_prior_qrag_attempt():
    from li.operator_service import OperatorService
    assert OperatorService._discovery_mode(("qrag_ready", "qrag_search", "manifest_current", "live_current")) == "manifest_then_live"


def test_find_no_hit_fallback_records_the_durable_manifest_live_mode(tmp_path):
    from li.qrag_client import DiscoveryResult
    result = DiscoveryResult(query="needle", status="not_checked", truth="NOT_CHECKED",
                             source_chain=("qrag_ready", "qrag_search", "manifest_current", "live_current"),
                             qrag_outcome="no_match")
    service, projects, project, _root = _find_service(tmp_path, lambda *_args: result)
    found = service.find("needle")
    assert found.truth == "NOT_CHECKED"
    assert projects.refreshes(project.id)[0]["mode"] == "manifest_then_live"
    projects.close()


@pytest.mark.parametrize("status,outcome", [("not_checked", "unavailable"), ("not_checked", "no_match"),
                                               ("not_checked", "timeout"), ("not_checked", "malformed")])
def test_find_no_hit_outcomes_are_not_checked_not_absence(tmp_path, status, outcome):
    from li.qrag_client import DiscoveryResult
    result = DiscoveryResult(query="needle", status=status, truth="NOT_CHECKED", source_chain=("qrag_ready",),
                             qrag_ready=False, qrag_outcome=outcome, warnings=(outcome,))
    service, projects, project, _root = _find_service(tmp_path, lambda *_args: result)
    found = service.find("needle")
    assert found.kind == "not_checked" and found.truth == "NOT_CHECKED" and found.hits == ()
    assert projects.retrievals(project.id) == []
    refresh = projects.refreshes(project.id)[0]
    assert (refresh["status"], refresh["truth"], refresh["complete"]) == ("unavailable", "NOT_CHECKED", 0)
    projects.close()


def test_find_never_persists_a_hit_from_a_nonconfirmed_discovery_payload(tmp_path):
    from li.qrag_client import DiscoveryResult, QragHit
    source = tmp_path / "project" / "answer.txt"
    source.parent.mkdir(); source.write_text("needle\n", encoding="utf-8")
    hit = QragHit(path=str(source), sha256=hashlib.sha256(source.read_bytes()).hexdigest(), line_start=1,
                  line_end=1, excerpt="needle", source="qrag_current")
    discovery = DiscoveryResult(query="needle", status="not_checked", truth="NOT_CHECKED", hits=(hit,),
                                source_chain=("qrag_ready",), qrag_outcome="malformed")
    service, projects, project, _root = _find_service(tmp_path, lambda *_args: discovery)
    found = service.find("needle")
    assert found.truth == "NOT_CHECKED" and found.hits == () and projects.retrievals(project.id) == []
    projects.close()


def test_find_refuses_sensitive_or_invalid_query_and_missing_project_without_calling_discovery(tmp_path):
    calls = []
    service, projects, _project, _root = _find_service(tmp_path, lambda *_args: calls.append("called"))
    assert service.find("token=do-not-echo").kind == "refused"
    assert service.find("").kind == "refused" and service.find("x" * 1001).kind == "refused"
    projects._conn.execute("UPDATE projects SET active=0"); projects._conn.commit()
    assert service.find("needle").kind == "missing-project"
    assert calls == [] and projects.retrievals(_project.id) == []
    projects.close()


def test_find_refresh_persistence_failure_is_honest_and_never_raises(tmp_path, monkeypatch):
    from li.qrag_client import DiscoveryResult
    service, projects, _project, _root = _find_service(tmp_path, lambda *_args: DiscoveryResult(
        query="needle", status="not_checked", truth="NOT_CHECKED", qrag_outcome="unavailable"))
    monkeypatch.setattr(projects, "record_refresh", lambda **_kwargs: (_ for _ in ()).throw(OSError("forced")))
    found = service.find("needle")
    assert found.kind == "unavailable" and found.persistence == "NOT_CHECKED" and found.hits == ()
    projects.close()


def test_find_discovery_and_retrieval_failures_are_operational_not_false_citations(tmp_path, monkeypatch):
    from li.qrag_client import DiscoveryResult, QragHit
    source = tmp_path / "project" / "answer.py"
    source.parent.mkdir(); source.write_text("needle\n", encoding="utf-8")
    hit = QragHit(path=str(source), sha256=hashlib.sha256(source.read_bytes()).hexdigest(), line_start=1,
                  line_end=1, excerpt="needle", source="live_current")
    service, projects, _project, _root = _find_service(tmp_path, lambda *_args: DiscoveryResult(
        query="needle", status="confirmed", truth="CONFIRMED", hits=(hit,), qrag_outcome="unavailable"))
    monkeypatch.setattr(projects, "record_retrieval", lambda **_kwargs: (_ for _ in ()).throw(OSError("forced")))
    failed_persistence = service.find("needle")
    assert failed_persistence.kind == "partial" and failed_persistence.persistence == "NOT_CHECKED"
    assert failed_persistence.truth == "NOT_CHECKED" and failed_persistence.hits == ()
    projects.close()

    unavailable_root = tmp_path / "unavailable"; unavailable_root.mkdir()
    unavailable, unavailable_projects, _project, _root = _find_service(
        unavailable_root, lambda *_args: (_ for _ in ()).throw(OSError("offline")))
    found = unavailable.find("needle")
    assert found.kind == "unavailable" and found.truth == "NOT_CHECKED" and found.hits == ()
    unavailable_projects.close()


def test_find_excludes_changed_and_sensitive_hits_from_confirmed_citations(tmp_path):
    from li.qrag_client import DiscoveryResult, QragHit
    source = tmp_path / "project" / "changed.py"
    source.parent.mkdir(); source.write_text("needle\n", encoding="utf-8")
    stale_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    secret = tmp_path / "project" / ".env"
    secret.write_text("token=never-return\n", encoding="utf-8")
    def discover(description, root):
        source.write_text("changed after discovery\n", encoding="utf-8")
        return DiscoveryResult(query=description, status="confirmed", truth="CONFIRMED", source_chain=("live_current",),
                               hits=(QragHit(path=str(source), sha256=stale_hash, line_start=1, line_end=1, excerpt="needle", source="live_current"),
                                     QragHit(path=str(secret), sha256="a" * 64, line_start=1, line_end=1, excerpt="token=never-return", source="live_current")),
                               qrag_outcome="unavailable", live_search_bound={"truncated": False})
    service, projects, project, _root = _find_service(tmp_path, discover)
    found = service.find("needle")
    assert found.kind == "partial" and found.hits == () and found.persistence == "NOT_CHECKED"
    assert found.skipped_count >= 2 and "never-return" not in str(found)
    assert projects.retrievals(project.id) == []
    projects.close()
