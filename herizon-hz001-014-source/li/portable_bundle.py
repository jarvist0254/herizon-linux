"""HZ045 Portable Bundle: pure-data builder, validator, and dry-run import planner.

This module implements an isolated HZ045 pure-data slice without filesystem,
database, or network side effects. All operations are deterministic, in-memory,
and invariant under record ordering.
"""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple

BUNDLE_VERSION: int = 1

RECORD_TYPES: Tuple[str, ...] = (
    "projects",
    "conversations",
    "messages",
    "switches",
    "checkpoints",
    "attachments",
)

PROJECT_FIELDS: frozenset[str] = frozenset(
    {"id", "name", "created_at", "updated_at", "logical_root_id"}
)

CONVERSATION_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "title",
        "created_at",
        "updated_at",
        "pinned",
        "archived_at",
        "active_branch_id",
        "project_id",
    }
)

MESSAGE_FIELDS: frozenset[str] = frozenset(
    {"id", "conversation_id", "role", "content", "model", "created_at"}
)

SWITCH_FIELDS: frozenset[str] = frozenset(
    {"id", "conversation_id", "source", "target", "created_at"}
)

CHECKPOINT_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "conversation_id",
        "summary",
        "start_message_id",
        "end_message_id",
        "source_hash",
        "created_at",
    }
)

ATTACHMENT_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "conversation_id",
        "message_id",
        "original_name",
        "mime_type",
        "size_bytes",
        "sha256",
        "relative_path",
        "kind",
        "payload_available",
        "created_at",
    }
)

ALLOWED_FIELDS: Dict[str, frozenset[str]] = {
    "projects": PROJECT_FIELDS,
    "conversations": CONVERSATION_FIELDS,
    "messages": MESSAGE_FIELDS,
    "switches": SWITCH_FIELDS,
    "checkpoints": CHECKPOINT_FIELDS,
    "attachments": ATTACHMENT_FIELDS,
}

_DEVICE_NAME_PATTERN = re.compile(
    r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$", re.IGNORECASE
)
_INVALID_PATH_CHARS_PATTERN = re.compile(r'[\x00-\x1f*?"<>|]')


class BundleValidationError(ValueError):
    """Raised when portable bundle validation fails."""


def _is_exact_str(value: Any) -> bool:
    return type(value) is str


def _is_exact_bool(value: Any) -> bool:
    return type(value) is bool


def _is_exact_int(value: Any) -> bool:
    return type(value) is int


def _coerce_record_id(value: Any) -> Optional[str]:
    if type(value) is int:
        return str(value)
    if type(value) is str and value:
        return value
    return None


def _is_lexical_absolute_path(path_str: str) -> bool:
    if re.match(r"^[a-zA-Z]:[\\/]", path_str):
        return True
    # Double separators are reserved for UNC, requiring both server and share.
    if path_str.startswith(("//", "\\\\")):
        parts = re.split(r"[\\/]", path_str[2:])
        return len(parts) >= 2 and all(part not in ("", ".", "..") for part in parts[:2])
    # A single backslash is rooted on the current Windows drive, not absolute.
    return path_str.startswith("/")


def _is_valid_timestamp(value: Any) -> bool:
    if type(value) is bool:
        return False
    if type(value) in (int, float):
        return True
    if type(value) is str and len(value.strip()) > 0:
        return True
    return False


def canonical_json(data: Any) -> str:
    """Produce canonical, whitespace-minimized, sorted JSON string."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_record_hash(record: Dict[str, Any]) -> str:
    """Compute deterministic SHA-256 digest of a canonicalized record."""
    canonical_str = canonical_json(record)
    return hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()


def compute_aggregate_digest(
    counts: Dict[str, int], record_digests: Dict[str, Dict[str, str]]
) -> str:
    """Compute aggregate digest invariant under input record ordering."""
    lines: List[str] = []
    counts_header = ",".join(f"{k}={counts.get(k, 0)}" for k in sorted(RECORD_TYPES))
    lines.append(counts_header)
    for rec_type in sorted(RECORD_TYPES):
        sub_digests = record_digests.get(rec_type, {})
        for rec_id in sorted(sub_digests.keys()):
            lines.append(f"{rec_type}:{rec_id}:{sub_digests[rec_id]}")
    payload = "\n".join(lines)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def validate_attachment_relative_path(path: Any) -> Tuple[bool, Optional[str]]:
    """Lexically validate an attachment relative path against security constraints."""
    if not isinstance(path, str) or not path.strip():
        return False, "Attachment relative_path must be a non-empty string."
    if path.startswith("/") or path.startswith("\\"):
        return False, f"Attachment path '{path}' must not be absolute."
    if re.match(r"^[a-zA-Z]:", path):
        return False, f"Attachment path '{path}' must not contain a drive prefix."
    if path.startswith("//") or path.startswith(r"\\"):
        return False, f"Attachment path '{path}' must not contain a UNC prefix."
    if _INVALID_PATH_CHARS_PATTERN.search(path):
        return False, f"Attachment path '{path}' contains invalid characters."

    segments = re.split(r"[\\/]", path)
    if any(seg == "" for seg in segments):
        return False, f"Attachment path '{path}' contains empty path segments or trailing separators."

    for seg in segments:
        if seg == "..":
            return False, f"Attachment path '{path}' contains traversal segment '..'."
        if seg == ".":
            return False, f"Attachment path '{path}' contains relative segment '.'."
        if seg.endswith("."):
            return False, f"Attachment path '{path}' contains segment '{seg}' ending with '.'."
        if seg.endswith(" "):
            return False, f"Attachment path '{path}' contains segment '{seg}' ending with ASCII space."
        if ":" in seg:
            return False, f"Attachment path '{path}' contains stream separator ':'."
        if _DEVICE_NAME_PATTERN.match(seg):
            return False, f"Attachment path '{path}' contains reserved device name '{seg}'."

    return True, None


def is_broad_root(path_str: str) -> bool:
    """Identify broad or unsafe roots without host-specific resolution."""
    p = path_str.strip().replace("\\", "/")
    if p in ("", "/", ".", "\\"):
        return True
    if re.match(r"^[a-zA-Z]:/?$", p):
        return True
    if re.match(r"^//[^/]+/?$", p) or p in ("//", "///"):
        return True
    return False


def validate_destination_mapping(
    target_path: Any, allowed_roots: List[str]
) -> Tuple[bool, Optional[str]]:
    """Lexically validate a destination path against allowed destination roots."""
    if not isinstance(target_path, str) or not target_path.strip():
        return False, "Destination path must be a non-empty string."
    if not isinstance(target_path, str) or not target_path.strip():
        return False, "Destination path must be a non-empty string."
    if not _is_lexical_absolute_path(target_path):
        return False, f"Destination path '{target_path}' must be absolute."
    if is_broad_root(target_path):
        return False, f"Destination path '{target_path}' is a broad root."

    clean_target = target_path.replace("\\", "/").rstrip("/")
    target_segments = [s for s in clean_target.split("/") if s]
    if any(s == ".." for s in clean_target.split("/")):
        return False, f"Destination path '{target_path}' contains traversal segments."

    if not allowed_roots:
        return False, f"No allowed destination roots provided to validate '{target_path}'."

    matched = False
    for root in allowed_roots:
        if is_broad_root(root):
            continue
        if not _is_lexical_absolute_path(root):
            continue
        clean_root = root.replace("\\", "/").rstrip("/")
        if any(s == ".." for s in clean_root.split("/")):
            continue
        if clean_target == clean_root or clean_target.startswith(clean_root + "/"):
            matched = True
            break

    if not matched:
        return False, f"Destination path '{target_path}' escapes allowed destination roots."
    return True, None


@dataclass(frozen=True)
class ValidationResult:
    is_valid: bool
    status: str
    errors: List[str]
    warnings: List[str]
    record_counts: Dict[str, int]
    aggregate_digest: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def __getitem__(self, item: str) -> Any:
        return getattr(self, item)


@dataclass(frozen=True)
class ImportPlan:
    plan_type: str = "DRY_RUN_IMPORT_PLAN"
    status: str = "COMPLETE"
    is_executable: bool = True
    operations: List[Dict[str, Any]] = field(default_factory=list)
    refusals: List[str] = field(default_factory=list)
    missing_payloads: List[str] = field(default_factory=list)
    counts: Dict[str, int] = field(default_factory=dict)
    destination_mappings: Dict[str, str] = field(default_factory=dict)
    is_empty: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def __getitem__(self, item: str) -> Any:
        return getattr(self, item)


def build_bundle(
    data: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    *,
    projects: Optional[List[Dict[str, Any]]] = None,
    conversations: Optional[List[Dict[str, Any]]] = None,
    messages: Optional[List[Dict[str, Any]]] = None,
    switches: Optional[List[Dict[str, Any]]] = None,
    checkpoints: Optional[List[Dict[str, Any]]] = None,
    attachments: Optional[List[Dict[str, Any]]] = None,
    validate: bool = True,
) -> Dict[str, Any]:
    """Build a version-1 canonical portable bundle from pure record inputs.

    Input objects are never modified. Records are sorted by ID to guarantee
    digest and canonical JSON invariance under input ordering.
    """
    source_dict = data or {}
    norm_data: Dict[str, List[Dict[str, Any]]] = {
        key: copy.deepcopy(value) for key, value in source_dict.items()
    }

    overrides = {
        "projects": projects,
        "conversations": conversations,
        "messages": messages,
        "switches": switches,
        "checkpoints": checkpoints,
        "attachments": attachments,
    }
    for rec_type in RECORD_TYPES:
        if overrides[rec_type] is not None:
            norm_data[rec_type] = copy.deepcopy(overrides[rec_type])
        elif rec_type not in norm_data:
            norm_data[rec_type] = []

    if validate:
        unsupported_categories = [
            key for key in norm_data.keys() if key not in RECORD_TYPES
        ]
        if unsupported_categories:
            raise BundleValidationError(
                "Unsupported record categories in bundle data: "
                + ", ".join(sorted(unsupported_categories))
            )

    # Sort records deterministically by ID
    for rec_type in RECORD_TYPES:
        records = norm_data[rec_type]
        if isinstance(records, list):
            records.sort(key=lambda r: str(r.get("id", "")) if isinstance(r, dict) else "")

    counts: Dict[str, int] = {
        rec_type: len(norm_data[rec_type]) for rec_type in RECORD_TYPES
    }

    record_digests: Dict[str, Dict[str, str]] = {}
    for rec_type in RECORD_TYPES:
        record_digests[rec_type] = {}
        for record in norm_data[rec_type]:
            if isinstance(record, dict) and "id" in record:
                record_id = _coerce_record_id(record["id"])
                if record_id is not None:
                    record_digests[rec_type][record_id] = compute_record_hash(record)

    aggregate_digest = compute_aggregate_digest(counts, record_digests)

    bundle: Dict[str, Any] = {
        "bundle_version": BUNDLE_VERSION,
        "manifest": {
            "counts": counts,
            "record_digests": record_digests,
            "aggregate_digest": aggregate_digest,
        },
        "data": norm_data,
    }

    if validate:
        result = validate_bundle(bundle)
        if not result.is_valid:
            raise BundleValidationError(
                f"Cannot build invalid bundle: {'; '.join(result.errors)}"
            )

    return bundle


def validate_bundle(bundle: Any) -> ValidationResult:
    """Validate portable bundle structure, allowlists, types, foreign keys, and digests."""
    errors: List[str] = []
    warnings: List[str] = []

    if not isinstance(bundle, dict):
        return ValidationResult(
            is_valid=False,
            status="INVALID",
            errors=["Bundle root must be a dictionary."],
            warnings=[],
            record_counts={},
            aggregate_digest="",
        )

    version = bundle.get("bundle_version")
    if version != BUNDLE_VERSION or type(version) is not int:
        errors.append(f"Unsupported bundle_version '{version}'. Expected {BUNDLE_VERSION}.")

    manifest = bundle.get("manifest")
    data = bundle.get("data")
    if not isinstance(manifest, dict):
        errors.append("Bundle manifest must be a dictionary.")
    if not isinstance(data, dict):
        errors.append("Bundle data must be a dictionary.")

    if errors:
        return ValidationResult(
            is_valid=False,
            status="INVALID",
            errors=errors,
            warnings=warnings,
            record_counts={},
            aggregate_digest="",
        )

    declared_counts = manifest.get("counts", {})
    declared_digests = manifest.get("record_digests", {})
    declared_aggregate = manifest.get("aggregate_digest")

    actual_counts: Dict[str, int] = {}
    computed_digests: Dict[str, Dict[str, str]] = {}

    # Check data keys allowlist
    for k in data.keys():
        if k not in RECORD_TYPES:
            errors.append(f"Unsupported record category in bundle data: '{k}'.")

    # Validate records per category
    seen_ids: Dict[str, Set[str]] = {rec_type: set() for rec_type in RECORD_TYPES}
    id_to_record: Dict[str, Dict[str, Dict[str, Any]]] = {
        rec_type: {} for rec_type in RECORD_TYPES
    }

    for rec_type in RECORD_TYPES:
        records = data.get(rec_type, [])
        if not isinstance(records, list):
            errors.append(f"Category '{rec_type}' in data must be a list.")
            continue
        actual_counts[rec_type] = len(records)
        expected_count = declared_counts.get(rec_type)
        if type(expected_count) is not int or expected_count != len(records):
            errors.append(
                f"Count mismatch for '{rec_type}': declared {expected_count}, actual {len(records)}."
            )

        computed_digests[rec_type] = {}
        allowed_fields = ALLOWED_FIELDS[rec_type]

        for idx, rec in enumerate(records):
            if not isinstance(rec, dict):
                errors.append(f"Record at index {idx} in '{rec_type}' is not a dictionary.")
                continue

            rec_keys = set(rec.keys())
            if rec_keys != allowed_fields:
                missing = allowed_fields - rec_keys
                extra = rec_keys - allowed_fields
                if missing:
                    errors.append(
                        f"{rec_type} record missing required fields: {sorted(missing)}."
                    )
                if extra:
                    errors.append(
                        f"{rec_type} record contains unsupported fields: {sorted(extra)}."
                    )

            rec_id = _coerce_record_id(rec.get("id"))
            if rec_id is None:
                errors.append(
                    f"{rec_type} record at index {idx} has invalid or empty string 'id': {rec.get('id')!r}."
                )
                continue

            if rec_id in seen_ids[rec_type]:
                errors.append(f"Duplicate ID '{rec_id}' in '{rec_type}'.")
            else:
                seen_ids[rec_type].add(rec_id)
                id_to_record[rec_type][rec_id] = rec

            rec_hash = compute_record_hash(rec)
            computed_digests[rec_type][rec_id] = rec_hash

            # Validate specific field types
            if rec_type == "projects":
                if not _is_exact_str(rec.get("name")):
                    errors.append(f"Project '{rec_id}' name must be a string.")
                if not _is_valid_timestamp(rec.get("created_at")):
                    errors.append(f"Project '{rec_id}' created_at must be a valid timestamp.")
                if not _is_valid_timestamp(rec.get("updated_at")):
                    errors.append(f"Project '{rec_id}' updated_at must be a valid timestamp.")
                if not _is_exact_str(rec.get("logical_root_id")) or not rec.get("logical_root_id"):
                    errors.append(f"Project '{rec_id}' logical_root_id must be a non-empty string.")

            elif rec_type == "conversations":
                if not _is_exact_str(rec.get("title")):
                    errors.append(f"Conversation '{rec_id}' title must be a string.")
                if not _is_valid_timestamp(rec.get("created_at")):
                    errors.append(f"Conversation '{rec_id}' created_at must be a valid timestamp.")
                if not _is_valid_timestamp(rec.get("updated_at")):
                    errors.append(f"Conversation '{rec_id}' updated_at must be a valid timestamp.")
                if not _is_exact_bool(rec.get("pinned")):
                    errors.append(f"Conversation '{rec_id}' pinned must be an exact boolean.")
                archived_at = rec.get("archived_at")
                if archived_at is not None and not _is_valid_timestamp(archived_at):
                    errors.append(f"Conversation '{rec_id}' archived_at must be None or valid timestamp.")
                active_branch = rec.get("active_branch_id")
                if active_branch is not None and not _is_exact_str(active_branch):
                    errors.append(f"Conversation '{rec_id}' active_branch_id must be None or string.")
                project_id = rec.get("project_id")
                if project_id is not None and _coerce_record_id(project_id) is None:
                    errors.append(f"Conversation '{rec_id}' project_id must be None or string.")

            elif rec_type == "messages":
                if _coerce_record_id(rec.get("conversation_id")) is None:
                    errors.append(f"Message '{rec_id}' conversation_id must be a string.")
                if not _is_exact_str(rec.get("role")):
                    errors.append(f"Message '{rec_id}' role must be a string.")
                if not _is_exact_str(rec.get("content")):
                    errors.append(f"Message '{rec_id}' content must be a string.")
                model = rec.get("model")
                if model is not None and not _is_exact_str(model):
                    errors.append(f"Message '{rec_id}' model must be None or string.")
                if not _is_valid_timestamp(rec.get("created_at")):
                    errors.append(f"Message '{rec_id}' created_at must be a valid timestamp.")

            elif rec_type == "switches":
                if _coerce_record_id(rec.get("conversation_id")) is None:
                    errors.append(f"Switch '{rec_id}' conversation_id must be a string.")
                src = rec.get("source")
                if src is not None and not _is_exact_str(src):
                    errors.append(f"Switch '{rec_id}' source must be None or string.")
                if not _is_exact_str(rec.get("target")):
                    errors.append(f"Switch '{rec_id}' target must be a string.")
                if not _is_valid_timestamp(rec.get("created_at")):
                    errors.append(f"Switch '{rec_id}' created_at must be a valid timestamp.")

            elif rec_type == "checkpoints":
                if _coerce_record_id(rec.get("conversation_id")) is None:
                    errors.append(f"Checkpoint '{rec_id}' conversation_id must be a string.")
                summary = rec.get("summary")
                if not isinstance(summary, (dict, list)):
                    errors.append(f"Checkpoint '{rec_id}' summary must be structured data.")
                if _coerce_record_id(rec.get("start_message_id")) is None:
                    errors.append(f"Checkpoint '{rec_id}' start_message_id must be a string.")
                if _coerce_record_id(rec.get("end_message_id")) is None:
                    errors.append(f"Checkpoint '{rec_id}' end_message_id must be a string.")
                if not _is_exact_str(rec.get("source_hash")):
                    errors.append(f"Checkpoint '{rec_id}' source_hash must be a string.")
                if not _is_valid_timestamp(rec.get("created_at")):
                    errors.append(f"Checkpoint '{rec_id}' created_at must be a valid timestamp.")

            elif rec_type == "attachments":
                if _coerce_record_id(rec.get("conversation_id")) is None:
                    errors.append(f"Attachment '{rec_id}' conversation_id must be a string.")
                msg_id = rec.get("message_id")
                if msg_id is not None and _coerce_record_id(msg_id) is None:
                    errors.append(f"Attachment '{rec_id}' message_id must be None or string.")
                if not _is_exact_str(rec.get("original_name")):
                    errors.append(f"Attachment '{rec_id}' original_name must be a string.")
                if not _is_exact_str(rec.get("mime_type")):
                    errors.append(f"Attachment '{rec_id}' mime_type must be a string.")
                size_bytes = rec.get("size_bytes")
                if not _is_exact_int(size_bytes) or size_bytes < 0:
                    errors.append(f"Attachment '{rec_id}' size_bytes must be a non-negative integer.")
                if not _is_exact_str(rec.get("sha256")):
                    errors.append(f"Attachment '{rec_id}' sha256 must be a string.")
                path_ok, path_err = validate_attachment_relative_path(rec.get("relative_path"))
                if not path_ok:
                    errors.append(f"Attachment '{rec_id}' relative_path invalid: {path_err}")
                if not _is_exact_str(rec.get("kind")):
                    errors.append(f"Attachment '{rec_id}' kind must be a string.")
                if not _is_exact_bool(rec.get("payload_available")):
                    errors.append(f"Attachment '{rec_id}' payload_available must be an exact boolean.")
                if not _is_valid_timestamp(rec.get("created_at")):
                    errors.append(f"Attachment '{rec_id}' created_at must be a valid timestamp.")

    # Foreign Key & Endpoint referential integrity
    proj_ids = seen_ids["projects"]
    conv_ids = seen_ids["conversations"]
    msg_map: Dict[str, str] = {}
    for m_id, m_rec in id_to_record["messages"].items():
        m_conversation_id = _coerce_record_id(m_rec.get("conversation_id"))
        if m_conversation_id is not None:
            msg_map[m_id] = m_conversation_id

    for conv_id, conv in id_to_record["conversations"].items():
        p_id = _coerce_record_id(conv.get("project_id"))
        if p_id is not None and p_id not in proj_ids:
            errors.append(
                f"Conversation '{conv_id}' references unknown project_id '{p_id}'."
            )

    for msg_id, msg in id_to_record["messages"].items():
        c_id = _coerce_record_id(msg.get("conversation_id"))
        if c_id not in conv_ids:
            errors.append(
                f"Message '{msg_id}' references unknown conversation_id '{c_id}'."
            )

    for sw_id, sw in id_to_record["switches"].items():
        c_id = _coerce_record_id(sw.get("conversation_id"))
        if c_id not in conv_ids:
            errors.append(
                f"Switch '{sw_id}' references unknown conversation_id '{c_id}'."
            )

    for chk_id, chk in id_to_record["checkpoints"].items():
        c_id = _coerce_record_id(chk.get("conversation_id"))
        if c_id not in conv_ids:
            errors.append(
                f"Checkpoint '{chk_id}' references unknown conversation_id '{c_id}'."
            )
        start_id = _coerce_record_id(chk.get("start_message_id"))
        end_id = _coerce_record_id(chk.get("end_message_id"))
        if start_id not in msg_map:
            errors.append(
                f"Checkpoint '{chk_id}' start_message_id '{start_id}' does not exist."
            )
        elif msg_map[start_id] != c_id:
            errors.append(
                f"Checkpoint '{chk_id}' start_message_id '{start_id}' belongs to a different conversation."
            )
        if end_id not in msg_map:
            errors.append(
                f"Checkpoint '{chk_id}' end_message_id '{end_id}' does not exist."
            )
        elif msg_map[end_id] != c_id:
            errors.append(
                f"Checkpoint '{chk_id}' end_message_id '{end_id}' belongs to a different conversation."
            )

    for att_id, att in id_to_record["attachments"].items():
        c_id = _coerce_record_id(att.get("conversation_id"))
        if c_id not in conv_ids:
            errors.append(
                f"Attachment '{att_id}' references unknown conversation_id '{c_id}'."
            )
        m_id = _coerce_record_id(att.get("message_id"))
        if m_id is not None:
            if m_id not in msg_map:
                errors.append(
                    f"Attachment '{att_id}' references unknown message_id '{m_id}'."
                )
            elif msg_map[m_id] != c_id:
                errors.append(
                    f"Attachment '{att_id}' message_id '{m_id}' belongs to a different conversation."
                )

    # Verify Per-record digests
    for rec_type in RECORD_TYPES:
        type_declared = declared_digests.get(rec_type, {})
        if not isinstance(type_declared, dict):
            errors.append(f"record_digests for '{rec_type}' must be a dictionary.")
            continue
        for rec_id, comp_hash in computed_digests[rec_type].items():
            decl_hash = type_declared.get(rec_id)
            if decl_hash != comp_hash:
                errors.append(
                    f"Digest mismatch for {rec_type} '{rec_id}': declared {decl_hash!r}, computed {comp_hash!r}."
                )
        for extra_id in set(type_declared.keys()) - set(computed_digests[rec_type].keys()):
            errors.append(
                f"Extraneous digest in manifest for non-existent {rec_type} '{extra_id}'."
            )

    # Verify Aggregate digest
    expected_aggregate = compute_aggregate_digest(actual_counts, computed_digests)
    if declared_aggregate != expected_aggregate:
        errors.append(
            f"Aggregate digest mismatch: declared {declared_aggregate!r}, computed {expected_aggregate!r}."
        )

    is_valid = len(errors) == 0
    return ValidationResult(
        is_valid=is_valid,
        status="VALID" if is_valid else "INVALID",
        errors=errors,
        warnings=warnings,
        record_counts=actual_counts,
        aggregate_digest=expected_aggregate if is_valid else (str(declared_aggregate) if declared_aggregate else ""),
    )


def plan_import(
    bundle: Dict[str, Any],
    target_state: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    *,
    destination_mappings: Optional[Dict[str, str]] = None,
    allowed_destination_roots: Optional[List[str]] = None,
    project_destinations: Optional[Dict[str, str]] = None,
) -> ImportPlan:
    """Produce a dry-run import plan without filesystem or database side effects."""
    val_result = validate_bundle(bundle)
    if not val_result.is_valid:
        return ImportPlan(
            status="REFUSED",
            is_executable=False,
            refusals=list(val_result.errors),
            counts={"total": 0, "insert": 0, "idempotent": 0, "conflict": 0, "refused": len(val_result.errors)},
            destination_mappings={},
            is_empty=False,
        )

    dest_mappings = destination_mappings or project_destinations or {}
    allowed_roots = allowed_destination_roots or []
    refusals: List[str] = []

    for root in allowed_roots:
        if is_broad_root(root):
            refusals.append(f"Allowed destination root '{root}' is too broad.")
        if any(s == ".." for s in root.replace("\\", "/").split("/")):
            refusals.append(f"Allowed destination root '{root}' contains directory traversal.")

    bundle_projects = bundle.get("data", {}).get("projects", [])
    for proj in bundle_projects:
        p_id = proj["id"]
        if p_id not in dest_mappings:
            refusals.append(f"Missing required destination mapping for project '{p_id}'.")
        else:
            dest_path = dest_mappings[p_id]
            valid_path, path_err = validate_destination_mapping(dest_path, allowed_roots)
            if not valid_path:
                refusals.append(f"Project '{p_id}' destination mapping invalid: {path_err}")

    total_records = sum(
        len(bundle.get("data", {}).get(rec_type, [])) for rec_type in RECORD_TYPES
    )
    if total_records == 0:
        status = "REFUSED" if refusals else "COMPLETE"
        return ImportPlan(
            status=status,
            is_executable=(status == "COMPLETE"),
            operations=[],
            refusals=refusals,
            missing_payloads=[],
            counts={"total": 0, "insert": 0, "idempotent": 0, "conflict": 0, "refused": len(refusals)},
            destination_mappings=dest_mappings if status == "COMPLETE" else {},
            is_empty=True,
        )

    target_data = target_state or {}
    operations: List[Dict[str, Any]] = []
    missing_payloads: List[str] = []
    counts = {"total": 0, "insert": 0, "idempotent": 0, "conflict": 0, "refused": 0}

    for rec_type in RECORD_TYPES:
        bundle_recs = bundle.get("data", {}).get(rec_type, [])
        target_recs = target_data.get(rec_type, [])
        target_lookup: Dict[str, Dict[str, Any]] = {}
        for t_rec in target_recs:
            if isinstance(t_rec, dict) and "id" in t_rec:
                target_lookup[str(t_rec["id"])] = t_rec

        for rec in bundle_recs:
            rec_id = str(rec["id"])
            counts["total"] += 1

            if rec_type == "attachments":
                if not rec.get("payload_available", False):
                    missing_payloads.append(rec_id)

            if rec_id in target_lookup:
                t_rec = target_lookup[rec_id]
                rec_hash = bundle["manifest"]["record_digests"][rec_type][rec_id]
                target_hash = compute_record_hash(t_rec)
                if rec_hash == target_hash:
                    counts["idempotent"] += 1
                    operations.append(
                        {
                            "operation": "IDEMPOTENT_NOOP",
                            "entity_type": rec_type,
                            "entity_id": rec_id,
                            "detail": "Record matches existing target record byte-for-byte; no-op.",
                        }
                    )
                else:
                    counts["conflict"] += 1
                    conflict_msg = (
                        f"Conflict on {rec_type} '{rec_id}': target contains record with different data."
                    )
                    refusals.append(conflict_msg)
                    operations.append(
                        {
                            "operation": "REFUSED_CONFLICT",
                            "entity_type": rec_type,
                            "entity_id": rec_id,
                            "detail": conflict_msg,
                        }
                    )
            else:
                counts["insert"] += 1
                op_record: Dict[str, Any] = {
                    "operation": "INSERT",
                    "entity_type": rec_type,
                    "entity_id": rec_id,
                    "record": copy.deepcopy(rec),
                }
                if rec_type == "projects" and rec_id in dest_mappings:
                    op_record["destination_root"] = dest_mappings[rec_id]
                operations.append(op_record)

    counts["refused"] = len(refusals)
    if refusals:
        status = "REFUSED"
        is_executable = False
    elif missing_payloads:
        status = "INCOMPLETE"
        is_executable = False
    else:
        status = "COMPLETE"
        is_executable = True

    return ImportPlan(
        status=status,
        is_executable=is_executable,
        operations=operations,
        refusals=refusals,
        missing_payloads=missing_payloads,
        counts=counts,
        destination_mappings=dest_mappings if status != "REFUSED" else {},
        is_empty=False,
    )
