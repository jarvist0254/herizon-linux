"""Discriminating unit tests for HZ045 portable bundle builder, validator, and planner."""

import copy
import json
import unittest

from li.portable_bundle import (
    BundleValidationError,
    build_bundle,
    canonical_json,
    compute_aggregate_digest,
    compute_record_hash,
    plan_import,
    validate_attachment_relative_path,
    validate_bundle,
    validate_destination_mapping,
)


def make_sample_records():
    project = {
        "id": "proj-alpha",
        "name": "Alpha Project",
        "created_at": "2026-09-01T10:00:00Z",
        "updated_at": "2026-09-02T10:00:00Z",
        "logical_root_id": "root-alpha",
    }
    conversation = {
        "id": "conv-1",
        "title": "Architecture discussion",
        "created_at": "2026-09-01T10:05:00Z",
        "updated_at": "2026-09-01T10:30:00Z",
        "pinned": False,
        "archived_at": None,
        "active_branch_id": "b-main",
        "project_id": "proj-alpha",
    }
    message_1 = {
        "id": "msg-1",
        "conversation_id": "conv-1",
        "role": "user",
        "content": "Initial requirement statement",
        "model": "grok-build-0.1",
        "created_at": "2026-09-01T10:05:10Z",
    }
    message_2 = {
        "id": "msg-2",
        "conversation_id": "conv-1",
        "role": "assistant",
        "content": "Formal design response",
        "model": "grok-build-0.1",
        "created_at": "2026-09-01T10:06:00Z",
    }
    switch = {
        "id": "sw-1",
        "conversation_id": "conv-1",
        "source": "b-main",
        "target": "b-alt",
        "created_at": "2026-09-01T10:10:00Z",
    }
    checkpoint = {
        "id": "chk-1",
        "conversation_id": "conv-1",
        "summary": {"topics": ["spec", "export"], "tokens": 120},
        "start_message_id": "msg-1",
        "end_message_id": "msg-2",
        "source_hash": "a" * 64,
        "created_at": "2026-09-01T10:20:00Z",
    }
    attachment = {
        "id": "att-1",
        "conversation_id": "conv-1",
        "message_id": "msg-1",
        "original_name": "spec.pdf",
        "mime_type": "application/pdf",
        "size_bytes": 4096,
        "sha256": "b" * 64,
        "relative_path": "documents/spec.pdf",
        "kind": "document",
        "payload_available": True,
        "created_at": "2026-09-01T10:05:12Z",
    }
    return {
        "projects": [project],
        "conversations": [conversation],
        "messages": [message_1, message_2],
        "switches": [switch],
        "checkpoints": [checkpoint],
        "attachments": [attachment],
    }


class TestPortableBundle(unittest.TestCase):
    def test_canonical_json_and_digest_invariance(self):
        d1 = make_sample_records()
        d2 = make_sample_records()
        # Reverse order of messages in input
        d2["messages"] = [d2["messages"][1], d2["messages"][0]]

        bundle1 = build_bundle(data=d1)
        bundle2 = build_bundle(data=d2)

        self.assertEqual(
            bundle1["manifest"]["aggregate_digest"],
            bundle2["manifest"]["aggregate_digest"],
        )
        self.assertEqual(canonical_json(bundle1), canonical_json(bundle2))

    def test_input_objects_unmodified(self):
        raw = make_sample_records()
        frozen_copy = copy.deepcopy(raw)
        build_bundle(data=raw)
        self.assertEqual(raw, frozen_copy)

    def test_free_text_messages_preserved_without_alteration(self):
        raw = make_sample_records()
        sensitive_text = "KEY=secret123; DO NOT TOUCH; line\nbreak; tab\tvalue"
        raw["messages"][0]["content"] = sensitive_text
        bundle = build_bundle(data=raw)
        self.assertEqual(bundle["data"]["messages"][0]["content"], sensitive_text)

    def test_reject_unsupported_project_fields(self):
        raw = make_sample_records()
        raw["projects"][0]["host_root_path"] = "/local/root/escape"
        with self.assertRaises(BundleValidationError):
            build_bundle(data=raw)

    def test_reject_bool_pretending_to_int(self):
        raw = make_sample_records()
        raw["attachments"][0]["size_bytes"] = True
        with self.assertRaises(BundleValidationError):
            build_bundle(data=raw)

    def test_reject_bool_pretending_to_timestamp(self):
        raw = make_sample_records()
        raw["conversations"][0]["created_at"] = False
        with self.assertRaises(BundleValidationError):
            build_bundle(data=raw)

    def test_reject_duplicate_ids(self):
        raw = make_sample_records()
        dupe_msg = copy.deepcopy(raw["messages"][0])
        raw["messages"].append(dupe_msg)
        with self.assertRaises(BundleValidationError):
            build_bundle(data=raw)

    def test_reject_dangling_conversation_project(self):
        raw = make_sample_records()
        raw["conversations"][0]["project_id"] = "proj-nonexistent"
        with self.assertRaises(BundleValidationError):
            build_bundle(data=raw)

    def test_reject_dangling_message_conversation(self):
        raw = make_sample_records()
        raw["messages"][0]["conversation_id"] = "conv-nonexistent"
        with self.assertRaises(BundleValidationError):
            build_bundle(data=raw)

    def test_reject_checkpoint_endpoint_missing(self):
        raw = make_sample_records()
        raw["checkpoints"][0]["start_message_id"] = "msg-missing"
        with self.assertRaises(BundleValidationError):
            build_bundle(data=raw)

    def test_reject_checkpoint_endpoint_cross_conversation(self):
        raw = make_sample_records()
        conv2 = copy.deepcopy(raw["conversations"][0])
        conv2["id"] = "conv-2"
        raw["conversations"].append(conv2)
        raw["messages"][1]["conversation_id"] = "conv-2"
        with self.assertRaises(BundleValidationError):
            build_bundle(data=raw)

    def test_reject_attachment_endpoint_cross_conversation(self):
        raw = make_sample_records()
        conv2 = copy.deepcopy(raw["conversations"][0])
        conv2["id"] = "conv-2"
        raw["conversations"].append(conv2)
        raw["messages"][0]["conversation_id"] = "conv-2"
        with self.assertRaises(BundleValidationError):
            build_bundle(data=raw)

    def test_attachment_relative_path_safety(self):
        bad_paths = [
            "/absolute/path/file.txt",
            "\\absolute\\win\\file.txt",
            "C:/win/drive/file.txt",
            "D:\\win\\drive\\file.txt",
            "//server/share/file.txt",
            "\\\\server\\share\\file.txt",
            "safe/dir/../../escape.txt",
            "safe/./current.txt",
            "safe//empty_segment.txt",
            "safe/stream:alias.txt",
            "safe/nul.txt",
            "safe/CON/file.txt",
            "safe/aux",
            "safe/com1.bin",
            "safe/lpt2",
            "safe/with*star.txt",
            "safe/with?question.txt",
        ]
        for path in bad_paths:
            ok, err = validate_attachment_relative_path(path)
            self.assertFalse(ok, f"Path '{path}' unexpectedly passed validation: {err}")

        good_paths = [
            "documents/spec.pdf",
            "logs/2026/run1.log",
            "data_file.json",
            "nested/deeply/embedded/asset.png",
        ]
        for path in good_paths:
            ok, err = validate_attachment_relative_path(path)
            self.assertTrue(ok, f"Path '{path}' failed validation: {err}")

    def test_validate_destination_mapping_rejects_relative_paths(self):
        ok, err = validate_destination_mapping("relative/project", ["relative"])
        self.assertFalse(ok, f"Relative destination was accepted: {err}")
        self.assertIn("absolute", err.lower())

    def test_validate_destination_mapping_accepts_only_absolute_allowed_roots(self):
        ok, err = validate_destination_mapping("/safe/storage/projects/alpha", ["relative"])
        self.assertFalse(ok, f"Relative allowed root was accepted: {err}")

    def test_windows_trailing_dot_attachment_path_rejected(self):
        ok, err = validate_attachment_relative_path("docs/file.")
        self.assertFalse(ok, f"Trailing-dot path was accepted: {err}")
        self.assertIn("ending with '.'", err)

    def test_validation_detects_tampered_count(self):
        bundle = build_bundle(data=make_sample_records())
        bundle["manifest"]["counts"]["messages"] = 999
        res = validate_bundle(bundle)
        self.assertFalse(res.is_valid)
        self.assertTrue(any("Count mismatch" in err for err in res.errors))

    def test_build_bundle_rejects_unknown_record_category(self):
        raw = {"unsupported_records": [{"id": "lost"}]}
        with self.assertRaises(BundleValidationError) as cm:
            build_bundle(data=raw)
        self.assertIn("Unsupported record categories", str(cm.exception))

    def test_build_bundle_preserves_unknown_record_category_when_not_validating(self):
        raw = {"unsupported_records": [{"id": "lost"}]}
        bundle = build_bundle(data=raw, validate=False)
        self.assertIn("unsupported_records", bundle["data"])

    def test_validation_detects_tampered_record_digest(self):
        bundle = build_bundle(data=make_sample_records())
        bundle["data"]["messages"][0]["content"] = "tampered content"
        res = validate_bundle(bundle)
        self.assertFalse(res.is_valid)
        self.assertTrue(any("Digest mismatch" in err for err in res.errors))

    def test_validation_detects_tampered_aggregate_digest(self):
        bundle = build_bundle(data=make_sample_records())
        bundle["manifest"]["aggregate_digest"] = "0" * 64
        res = validate_bundle(bundle)
        self.assertFalse(res.is_valid)
        self.assertTrue(any("Aggregate digest mismatch" in err for err in res.errors))

    def test_build_bundle_accepts_integer_record_ids(self):
        raw = make_sample_records()
        raw["projects"][0]["id"] = 101
        raw["conversations"][0]["id"] = 202
        raw["conversations"][0]["project_id"] = 101
        raw["messages"][0]["id"] = 303
        raw["messages"][1]["id"] = 304
        raw["messages"][0]["conversation_id"] = 202
        raw["messages"][1]["conversation_id"] = 202
        raw["switches"][0]["id"] = 405
        raw["switches"][0]["conversation_id"] = 202
        raw["checkpoints"][0]["id"] = 506
        raw["checkpoints"][0]["conversation_id"] = 202
        raw["checkpoints"][0]["start_message_id"] = 303
        raw["checkpoints"][0]["end_message_id"] = 304
        raw["attachments"][0]["id"] = 607
        raw["attachments"][0]["conversation_id"] = 202
        raw["attachments"][0]["message_id"] = 303
        bundle = build_bundle(data=raw)
        self.assertEqual(bundle["manifest"]["counts"]["projects"], 1)
        self.assertIn("101", bundle["manifest"]["record_digests"]["projects"])
        self.assertEqual(bundle["data"]["projects"][0]["id"], 101)

    def test_plan_import_successful_complete(self):
        bundle = build_bundle(data=make_sample_records())
        dest_mappings = {"proj-alpha": "/safe/storage/projects/alpha"}
        allowed_roots = ["/safe/storage/projects"]
        plan = plan_import(
            bundle,
            target_state={},
            destination_mappings=dest_mappings,
            allowed_destination_roots=allowed_roots,
        )
        self.assertEqual(plan.status, "COMPLETE")
        self.assertTrue(plan.is_executable)
        self.assertEqual(plan.counts["insert"], 7)
        self.assertEqual(plan.counts["idempotent"], 0)
        self.assertEqual(plan.counts["conflict"], 0)
        self.assertEqual(len(plan.refusals), 0)

    def test_plan_import_missing_destination_mapping_refused(self):
        bundle = build_bundle(data=make_sample_records())
        plan = plan_import(
            bundle,
            target_state={},
            destination_mappings={},
            allowed_destination_roots=["/safe/storage/projects"],
        )
        self.assertEqual(plan.status, "REFUSED")
        self.assertFalse(plan.is_executable)
        self.assertTrue(any("Missing required destination mapping" in r for r in plan.refusals))

    def test_plan_import_broad_destination_refused(self):
        bundle = build_bundle(data=make_sample_records())
        plan = plan_import(
            bundle,
            target_state={},
            destination_mappings={"proj-alpha": "/"},
            allowed_destination_roots=["/"],
        )
        self.assertEqual(plan.status, "REFUSED")
        self.assertTrue(any("broad root" in r for r in plan.refusals))

    def test_plan_import_destination_escape_refused(self):
        bundle = build_bundle(data=make_sample_records())
        dest_mappings = {"proj-alpha": "/unsafe/escaped/path"}
        allowed_roots = ["/safe/storage/projects"]
        plan = plan_import(
            bundle,
            target_state={},
            destination_mappings=dest_mappings,
            allowed_destination_roots=allowed_roots,
        )
        self.assertEqual(plan.status, "REFUSED")
        self.assertTrue(any("escapes allowed destination roots" in r for r in plan.refusals))

    def test_plan_import_idempotent_no_duplicate(self):
        raw = make_sample_records()
        bundle = build_bundle(data=raw)
        dest_mappings = {"proj-alpha": "/safe/storage/projects/alpha"}
        allowed_roots = ["/safe/storage/projects"]

        # Target already has the exact message_1 and project
        target_state = {
            "projects": [copy.deepcopy(raw["projects"][0])],
            "messages": [copy.deepcopy(raw["messages"][0])],
        }
        plan = plan_import(
            bundle,
            target_state=target_state,
            destination_mappings=dest_mappings,
            allowed_destination_roots=allowed_roots,
        )
        self.assertEqual(plan.status, "COMPLETE")
        self.assertEqual(plan.counts["idempotent"], 2)
        self.assertEqual(plan.counts["insert"], 5)
        self.assertEqual(plan.counts["conflict"], 0)

    def test_plan_import_target_collision_different_data_refused(self):
        raw = make_sample_records()
        bundle = build_bundle(data=raw)
        dest_mappings = {"proj-alpha": "/safe/storage/projects/alpha"}
        allowed_roots = ["/safe/storage/projects"]

        colliding_message = copy.deepcopy(raw["messages"][0])
        colliding_message["content"] = "Completely different content under same ID"
        target_state = {"messages": [colliding_message]}

        plan = plan_import(
            bundle,
            target_state=target_state,
            destination_mappings=dest_mappings,
            allowed_destination_roots=allowed_roots,
        )
        self.assertEqual(plan.status, "REFUSED")
        self.assertFalse(plan.is_executable)
        self.assertEqual(plan.counts["conflict"], 1)
        self.assertTrue(any("Conflict on messages 'msg-1'" in r for r in plan.refusals))

    def test_plan_import_missing_attachment_payload_yields_incomplete(self):
        raw = make_sample_records()
        raw["attachments"][0]["payload_available"] = False
        bundle = build_bundle(data=raw)
        dest_mappings = {"proj-alpha": "/safe/storage/projects/alpha"}
        allowed_roots = ["/safe/storage/projects"]

        plan = plan_import(
            bundle,
            target_state={},
            destination_mappings=dest_mappings,
            allowed_destination_roots=allowed_roots,
        )
        self.assertEqual(plan.status, "INCOMPLETE")
        self.assertFalse(plan.is_executable)
        self.assertEqual(plan.missing_payloads, ["att-1"])
        self.assertEqual(len(plan.refusals), 0)

    def test_plan_import_empty_bundle_handling(self):
        bundle = build_bundle(data={})
        plan = plan_import(bundle, target_state={})
        self.assertEqual(plan.status, "COMPLETE")
        self.assertTrue(plan.is_executable)
        self.assertTrue(plan.is_empty)
        self.assertEqual(len(plan.operations), 0)
        self.assertEqual(plan.counts["total"], 0)


if __name__ == "__main__":
    unittest.main()
