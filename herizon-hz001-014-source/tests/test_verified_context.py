def test_explicit_larger_evidence_budget_diversifies_live_files(monkeypatch, tmp_path):
    import hashlib
    from li import qrag_client
    from li.verified_context import verified_context
    hits = []
    for index in range(3):
        path = tmp_path / f"audit-{index}.md"
        path.write_text("audit\n" + f"Finding-{index} " * 3000)
        hits.append(qrag_client.QragHit(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    monkeypatch.setattr(qrag_client, "discover", lambda query, root: qrag_client.DiscoveryResult(
        query=query, status="confirmed", truth="CONFIRMED", hits=tuple(hits)))
    package = verified_context("audit", tmp_path, byte_budget=20000)
    sizes = [len(context.encode()) for _, context in package["contexts"]]
    assert 8000 < sum(sizes) <= 20000
    assert len(package["sources"]) == 3
    assert min(sizes) > 4000
    assert package["budget"]["used_bytes"] == sum(sizes)
    assert package["budget"]["limit_bytes"] == 20000


def test_evidence_budget_rejects_unbounded_or_boolean_allocation(tmp_path):
    import pytest
    from li.verified_context import verified_context
    for value in (True, -1, 10000000):
        with pytest.raises(ValueError, match="byte budget"):
            verified_context("audit", tmp_path, byte_budget=value)


def test_natural_file_request_extracts_search_terms_and_supplies_live_report(monkeypatch, tmp_path):
    from li import qrag_client
    from li.verified_context import verified_context
    path = tmp_path / "E01_AUDIT_POST_SHIP_20260514.md"
    path.write_text("# Audit report\n\nDelivery checks passed.\nAudio synchronization needs follow-up.\n")
    captured = []
    def http(method, url, payload=None):
        if method == "GET": return 200, {"ready": True}
        captured.append(payload["query"])
        return 200, {"status": "OK", "truth": "INDEXED_HISTORICAL", "bound": {}, "hits": [{"path": str(path), "excerpt": "invented index content"}]}
    monkeypatch.setattr(qrag_client, "_http_json", http)
    package = verified_context("Find E01 AUDIT POST SHIP 20260514. Summarize the audit report in 100 words and name the source file. Use only the supplied local file evidence.", tmp_path)
    assert captured == ["E01 AUDIT POST SHIP 20260514"]
    assert "Audio synchronization needs follow-up" in package["contexts"][0][1]
    assert "invented" not in str(package)


def test_quoted_filename_is_used_as_retrieval_query(monkeypatch, tmp_path):
    from li import qrag_client
    from li.verified_context import verified_context
    captured = []
    def discover(query, root):
        captured.append(query)
        return qrag_client.DiscoveryResult(query=query, status="not_checked", truth="NOT_CHECKED")
    monkeypatch.setattr(qrag_client, "discover", discover)
    verified_context('Summarize "release-notes.md" in 100 words.', tmp_path)
    assert captured == ["release-notes.md"]


def test_context_budget_counts_utf8_wrappers_and_reports_omitted_sources(monkeypatch, tmp_path):
    import hashlib
    from li import qrag_client
    from li.verified_context import verified_context
    hits = []
    for index in range(5):
        path = tmp_path / f"audit-{index}.md"
        path.write_text("audit\n" + "界" * 9000, encoding="utf-8")
        hits.append(qrag_client.QragHit(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    monkeypatch.setattr(qrag_client, "discover", lambda query, root: qrag_client.DiscoveryResult(query=query, status="confirmed", truth="CONFIRMED", hits=tuple(hits)))
    package = verified_context("audit", tmp_path)
    assert sum(len(context.encode("utf-8")) for _, context in package["contexts"]) <= 8000
    assert len(package["sources"]) == len(package["contexts"])
    assert package["skipped_count"] > 0


def test_quoted_full_path_keeps_parent_components_in_relevance_check(monkeypatch, tmp_path):
    import hashlib
    from li import qrag_client
    from li.verified_context import verified_context
    folder = tmp_path / "documents"
    folder.mkdir()
    path = folder / "audit.md"
    path.write_text("Verified audit finding")
    hit = qrag_client.QragHit(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    monkeypatch.setattr(qrag_client, "discover", lambda query, root: qrag_client.DiscoveryResult(query=query, status="confirmed", truth="CONFIRMED", hits=(hit,)))
    package = verified_context(f'Summarize "{path}" in 100 words.', tmp_path)
    assert len(package["contexts"]) == 1
    assert "Verified audit finding" in package["contexts"][0][1]


def test_empty_or_irrelevant_or_changed_live_evidence_is_not_confirmed(monkeypatch, tmp_path):
    import hashlib
    from li import qrag_client
    from li.verified_context import verified_context
    empty = tmp_path / "empty.md"
    unrelated = tmp_path / "unrelated.md"
    changed = tmp_path / "audit.md"
    empty.write_text("")
    unrelated.write_text("A completely unrelated cooking guide")
    changed.write_text("audit current content")
    hits = [qrag_client.QragHit(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest()) for path in (empty, unrelated, changed)]
    changed.write_text("audit changed content")
    monkeypatch.setattr(qrag_client, "discover", lambda query, root: qrag_client.DiscoveryResult(query=query, status="confirmed", truth="CONFIRMED", hits=tuple(hits)))
    package = verified_context("audit", tmp_path)
    assert package["sources"] == [] and package["contexts"] == []
    assert package["status"] == "NOT_CHECKED"
    assert package["skipped_count"] == 3


def test_qrag_context_uses_live_file_not_index_excerpt_and_rejects_missing(monkeypatch, tmp_path):
    from li import qrag_client
    from li.verified_context import verified_context
    path = tmp_path / "guide.md"
    path.write_text("project canary current verified content")
    def http(method, url, payload=None):
        if method == "GET": return 200, {"ready": True}
        return 200, {"status": "OK", "truth": "INDEXED_HISTORICAL", "bound": {}, "hits": [
            {"path": str(path), "excerpt": "stale fabricated content"},
            {"path": str(tmp_path / "missing.md"), "excerpt": "missing fabricated content"}]}
    monkeypatch.setattr(qrag_client, "_http_json", http)
    package = verified_context("project canary", tmp_path)
    assert len(package["sources"]) == 1
    assert "current verified content" in package["contexts"][0][1]
    assert "fabricated" not in str(package)
    assert package["status"] == "CONFIRMED"


def test_gateway_explicit_qrag_context_runs_off_event_loop(monkeypatch, tmp_path):
    import asyncio
    import threading
    from li.conversations import ConversationStore
    from li import verified_context as module
    from server import gateway
    path = tmp_path / "conversations.sqlite3"
    store = ConversationStore(path)
    conversation = store.create("qrag")
    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", path)
    monkeypatch.setattr(gateway, "_workspace_root", lambda body: tmp_path)
    loop_thread = threading.get_ident()
    def verified(query, root):
        assert threading.get_ident() != loop_thread
        assert root == tmp_path
        return {"sources": [{"id": "hash-1", "label": "guide.md", "kind": "retrieval"}],
                "contexts": [("hash-1", "verified reference canary")], "status": "CONFIRMED"}
    monkeypatch.setattr(module, "verified_context", verified)
    async def run():
        body = {"conversation_id": conversation.id, "qrag_retrieval": True}
        messages, owned, _, _, sources = await gateway._persistent_chat_messages(body, [{"role": "user", "content": "question"}])
        try:
            assert sources[0]["label"] == "guide.md"
            assert any("verified reference canary" in message["content"] for message in messages)
        finally: owned.close()
    try: asyncio.run(run())
    finally: store.close()


def test_gateway_tokenization_runs_off_loop_without_moving_sqlite_owner(monkeypatch, tmp_path):
    import asyncio
    import threading
    from li.conversations import ConversationStore
    from li.request_context import RequestPolicy
    from li.context_policy import allocate_budget
    from server import gateway
    path = tmp_path / "history.sqlite3"
    store = ConversationStore(path)
    conversation = store.create("thread ownership")
    store.append_message(conversation.id, "assistant", "remember this", "fake")
    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", path)
    owner = threading.get_ident()
    def count(text):
        assert threading.get_ident() != owner, "token counting blocked the event loop"
        return len(text)
    policy = RequestPolicy("fake", 4096, allocate_budget(4096, 1024), count, "test")
    async def run():
        messages, owned, cid, raw, _ = await gateway._persistent_chat_messages(
            {"conversation_id": conversation.id}, [{"role": "user", "content": "question"}], policy=policy)
        try:
            assert messages == [{"role": "assistant", "content": "remember this"},
                                {"role": "user", "content": "question"}]
            assert cid == conversation.id and raw == "question"
            # A connection moved to the worker would fail this real SQLite read.
            assert len(owned.messages(cid)) == 1
        finally:
            owned.close()
    try:
        asyncio.run(run())
        assert len(store.messages(conversation.id)) == 1
    finally:
        store.close()


def test_cancelled_prompt_assembly_closes_store_and_stops_further_counting(monkeypatch, tmp_path):
    import asyncio
    import sqlite3
    import threading
    import pytest
    from li import context
    from li.conversations import ConversationStore
    from li.request_context import RequestPolicy
    from li.context_policy import allocate_budget
    from server import gateway
    path = tmp_path / "cancel.sqlite3"
    with_store = ConversationStore(path)
    conversation = with_store.create("cancel")
    with_store.append_message(conversation.id, "assistant", "history", "fake")
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    calls, opened = [], []
    original_assemble = context.assemble
    def observed_assemble(*args, **kwargs):
        try: return original_assemble(*args, **kwargs)
        finally: finished.set()
    def new_store():
        store = ConversationStore(path)
        opened.append(store)
        return store
    def count(text):
        calls.append(text)
        entered.set()
        assert release.wait(3), "test did not release tokenizer"
        return len(text)
    monkeypatch.setattr(context, "assemble", observed_assemble)
    monkeypatch.setattr(gateway, "_conversation_store", new_store)
    policy = RequestPolicy("fake", 4096, allocate_budget(4096, 1024), count, "test")
    async def run():
        task = asyncio.create_task(gateway._persistent_chat_messages(
            {"conversation_id": conversation.id}, [{"role": "user", "content": "question"}], policy=policy))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError): await task
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                opened[0].messages(conversation.id)
        finally:
            release.set()
        assert await asyncio.to_thread(finished.wait, 2)
        assert calls == ["question"]
    try:
        asyncio.run(run())
        assert len(with_store.messages(conversation.id)) == 1
    finally:
        release.set()
        with_store.close()


def test_gateway_does_not_claim_evidence_omitted_by_context_budget(monkeypatch, tmp_path):
    from li.conversations import ConversationStore
    from server import gateway
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("budget")
    store.append_message(conversation.id, "assistant", "history " * 6100, "model")
    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", store.path)
    evidence = {"sources": [{"id": "qrag-canary", "label": "guide.md", "kind": "retrieval"}],
                "contexts": [("qrag-canary", "omitted " * 100)], "status": "CONFIRMED"}
    messages, owned, _, _, sources = gateway._persistent_direct_messages(
        {"conversation_id": conversation.id}, [{"role": "user", "content": "question"}], verified_evidence=evidence)
    try:
        assert not sources
        assert not any("omitted" in message["content"] for message in messages)
    finally:
        owned.close()
        store.close()


def test_persistent_direct_assembly_uses_actual_policy_and_reserves_files(monkeypatch, tmp_path):
    from li.conversations import ConversationStore
    from li.request_context import RequestPolicy
    from li.context_policy import allocate_budget
    from server import gateway
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("policy")
    store.append_message(conversation.id, "assistant", "history " * 6000, "model")
    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", store.path)
    policy = RequestPolicy("fake", 4096, allocate_budget(4096, 1024), len, "test")
    evidence = {"sources": [{"id": "file-one", "label": "guide.md"}],
                "contexts": [("file-one", "verified file evidence")], "status": "CONFIRMED"}
    messages, owned, _, _, sources = gateway._persistent_direct_messages(
        {"conversation_id": conversation.id}, [{"role": "user", "content": "question"}],
        verified_evidence=evidence, policy=policy)
    try:
        assert sources == evidence["sources"]
        assert any(message["content"] == "verified file evidence" for message in messages)
        assert sum(len(message["content"]) + 32 for message in messages) <= policy.budget.input_limit
        assert len(store.messages(conversation.id)) == 1
    finally:
        owned.close()
        store.close()


def test_attachment_content_is_reserved_before_history(monkeypatch, tmp_path):
    from li.conversations import ConversationStore
    from li.request_context import RequestPolicy
    from li.context_policy import allocate_budget
    from server import gateway
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    conversation = store.create("attachments")
    store.append_message(conversation.id, "assistant", "h" * 2200, "model")
    monkeypatch.setattr(gateway, "CONVERSATIONS_PATH", store.path)
    policy = RequestPolicy("fake", 4096, allocate_budget(4096, 1024), len, "test")
    messages, owned, _, raw, sources = gateway._persistent_direct_messages(
        {"conversation_id": conversation.id}, [{"role": "user", "content": "read this"}],
        attachment_contexts=[{"label": "notes.txt", "content": "a" * 1800, "id": "attachment-one"}],
        policy=policy)
    try:
        assert raw == "read this"
        assert "a" * 1800 in messages[-1]["content"]
        assert sum(len(message["content"]) + 32 for message in messages) <= policy.budget.input_limit
        assert sources[0]["id"] == "attachment-one"
        assert len(store.messages(conversation.id)) == 1
    finally:
        owned.close()
        store.close()


def test_identical_content_at_different_paths_has_distinct_evidence_ids(monkeypatch, tmp_path):
    from li import qrag_client
    from li.verified_context import verified_context
    first, second = tmp_path / "a.md", tmp_path / "b.md"
    for path in (first, second): path.write_text("same project canary")
    def http(method, url, payload=None):
        if method == "GET": return 200, {"ready": True}
        return 200, {"status": "OK", "hits": [{"path": str(path)} for path in (first, second)]}
    monkeypatch.setattr(qrag_client, "_http_json", http)
    result = verified_context("project canary", tmp_path)
    assert len(result["sources"]) == 2
    assert len({item["id"] for item in result["sources"]}) == 2
