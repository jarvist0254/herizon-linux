# HZ045 Portable Bundle Contract Specification (Slice 1)

## 1. Scope and System Boundary

This specification defines the canonical version-1 pure-data exchange contract for selected-project and conversation migrations under milestone HZ045.

### In Scope
- In-memory canonical serialization of selected projects, conversations, messages, branch switches, checkpoints, and attachment metadata.
- Strict structural allowlists and type validation (including rejection of booleans masquerading as numeric or timestamp types).
- Deterministic per-record digests (SHA-256) and aggregate bundle digests invariant under input record ordering.
- Lexical validation of safe relative attachment namespaces.
- Lexical validation of project destination roots against explicitly supplied allowed roots.
- Dry-run import planning distinguishing `INSERT`, `IDEMPOTENT_NOOP`, and `REFUSED_CONFLICT` operations.
- Explicit `COMPLETE`, `INCOMPLETE`, and `REFUSED` plan statuses.

### Out of Scope (Non-Goals)
- Direct execution of migrations against live storage or databases.
- File system side-effects, network transfers, or process spawns.
- Accessing, modifying, or transferring binary attachment payload contents.
- Host-dependent path resolution or OS-specific runtime adaptations.

---

## 2. Canonical Data Models and Strict Allowlists

Every record must contain exactly the declared fields. Extra keys, unknown schemas, and missing required keys are rejected with refusal.

### Native ID compatibility clarification

The examples below describe legacy string IDs, not a requirement to stringify native records. Native Local Intelligence uses string project/conversation/attachment IDs and integer message/switch/checkpoint IDs, with matching integer message references. The portable validator accepts non-empty strings or exact integers (never booleans) for record IDs and compatible references. Serialization preserves original typed values. Digest/lookup keys canonicalize IDs to strings; duplicate canonical identities must be refused. No native database migration or ID conversion is performed by this slice.

### Cross-platform lexical path contract

Destination roots must be drive-qualified Windows absolute paths, complete UNC server/share paths, or POSIX absolute paths. Double leading separators are reserved for UNC; incomplete server/share roots and single-backslash current-drive roots are refused. Attachment relative paths reject every segment ending in a dot or ASCII space. These lexical checks do not establish filesystem containment against symlinks or authorize migration.

### 2.1 Project Record (`projects`)
```json
{
  "id": "string (non-empty)",
  "name": "string",
  "created_at": "int | float | str (ISO-8601, not bool)",
  "updated_at": "int | float | str (ISO-8601, not bool)",
  "logical_root_id": "string (non-empty)"
}
```
*Note*: Host machine roots, credentials, permissions, and grants are strictly forbidden.

### 2.2 Conversation Record (`conversations`)
```json
{
  "id": "string (non-empty)",
  "title": "string",
  "created_at": "int | float | str (not bool)",
  "updated_at": "int | float | str (not bool)",
  "pinned": "bool (exact)",
  "archived_at": "int | float | str | null (not bool)",
  "active_branch_id": "string | null",
  "project_id": "string | null"
}
```

### 2.3 Message Record (`messages`)
```json
{
  "id": "string (non-empty)",
  "conversation_id": "string (non-empty)",
  "role": "string",
  "content": "string",
  "model": "string | null",
  "created_at": "int | float | str (not bool)"
}
```
*Note*: User message content is preserved verbatim without alteration.

### 2.4 Switch Record (`switches`)
```json
{
  "id": "string (non-empty)",
  "conversation_id": "string (non-empty)",
  "source": "string | null",
  "target": "string",
  "created_at": "int | float | str (not bool)"
}
```

### 2.5 Checkpoint Record (`checkpoints`)
```json
{
  "id": "string (non-empty)",
  "conversation_id": "string (non-empty)",
  "summary": "dict | list",
  "start_message_id": "string (non-empty)",
  "end_message_id": "string (non-empty)",
  "source_hash": "string",
  "created_at": "int | float | str (not bool)"
}
```
*Endpoint Constraint*: `start_message_id` and `end_message_id` must reference valid messages belonging to the same `conversation_id`.

### 2.6 Attachment Record (`attachments`)
```json
{
  "id": "string (non-empty)",
  "conversation_id": "string (non-empty)",
  "message_id": "string | null",
  "original_name": "string",
  "mime_type": "string",
  "size_bytes": "int (>= 0, exact, not bool)",
  "sha256": "string",
  "relative_path": "string (safe relative path)",
  "kind": "string",
  "payload_available": "bool (exact)",
  "created_at": "int | float | str (not bool)"
}
```

---

## 3. Path and Namespace Security Rules

### 3.1 Attachment Relative Namespace
Relative paths must conform to strict lexical safety:
- **No Absolute Paths**: Cannot start with `/` or `\`.
- **No Drive Prefixes**: Cannot match `^[a-zA-Z]:`.
- **No UNC Prefixes**: Cannot start with `//` or `\\`.
- **No Traversal**: Cannot contain `..` or `.` directory segments.
- **No Alternate Data Streams**: Cannot contain `:` within any segment.
- **No Reserved Device Names**: Segments cannot match `CON`, `PRN`, `AUX`, `NUL`, `COM1-9`, or `LPT1-9`.
- **No Control Characters**: No ASCII control characters, `*`, `?`, `"`, `<`, `>`, or `|`.

### 3.2 Destination Root Containment
- Project destination mappings must be explicitly provided for all bundled projects.
- Destination paths are lexically validated against `allowed_destination_roots`.
- Broad roots (e.g. `/`, `C:\`, `C:/`, `.`) are refused.
- Escapes and parent traversal segments (`..`) are refused.

---

## 4. Digest and Ordering Invariants

1. **Record Canonicalization**: Each record is serialized to JSON with sorted keys and minimal separators `(',', ':')`.
2. **Per-Record Digest**: SHA-256 of canonical record bytes.
3. **Aggregate Digest**: Deterministic SHA-256 of sorted record counts and per-record digests (`<type>:<id>:<digest>`).
4. **Ordering Invariance**: Input record order permutations produce identical digests and bundle JSON representations.

---

## 5. Dry-Run Import Planning Taxonomy

| Condition | Operation / Status | Behavior |
|---|---|---|
| Record absent in target | `INSERT` | Planned for insertion. |
| Target record has identical digest | `IDEMPOTENT_NOOP` | Skipped without duplication. |
| Target record has different digest | `REFUSED_CONFLICT` | Migration refused. |
| Missing project destination mapping | `REFUSED` | Refusal recorded. |
| Invalid/escaping destination path | `REFUSED` | Refusal recorded. |
| Schema / digest / FK validation failure | `REFUSED` | Refusal recorded. |
| `payload_available == false` on attachment | `INCOMPLETE` | Plan valid but unexecutable. |
| All operations valid, payloads available | `COMPLETE` | Executable dry-run plan. |
| 0 records in bundle | `COMPLETE` (empty) | Explicit empty migration no-op. |

## 6. Native synthetic fixture adapter (2026-09-13, intermediate slice)

`li/portable_migration.py` adds explicit `FixtureProfile`, `export_selected`, and
`import_disposable` for closed, exclusively owned **synthetic disposable profiles**.
This does not widen the pure bundle contract above or authorize live migration.
Both source and published native profile require `.hz045-disposable` with the
exact fixture marker. The marker is an operational interlock, not an OS sandbox.
All writers must be closed; nonempty WAL files are refused before immutable reads.
Concurrent writes, hostile path replacement races, and live online snapshots are
unsupported. Native imports are not integrated into application UI or startup.

Selected projects/conversations preserve original native TEXT project/conversation/
attachment IDs and INTEGER message/switch/checkpoint IDs, timestamps, relationships,
checkpoint summaries, and hash/size-verified attachment bytes. Native roots become
opaque logical IDs; destinations require explicit existing allowed-root mappings.
Quoted paths inside user message content remain unchanged. Neither schema selection
nor attachment-name screening proves that arbitrary message content has no secrets.

Populated selected project details/history are **refused**, not silently dropped.
Empty default details rows are supported. Active-project preference is intentionally
not restored and is disclosed in receipts. Imported attachment metadata uses existing
`not_applicable` status for **images only**, matching the native producer. Text and
document attachments are explicitly refused at export and import, including direct
native store import. Extracted text and reservations are absent; no migration parser
runs. Non-image extraction/status preservation requires a future explicit contract.

Schema screening compares supported table/column names and native primary-ID
types, plus SQLite integrity/foreign-key checks. It is not a complete equivalence
proof of every SQL constraint, trigger, index, or future schema migration. Only
fixtures created by the current native stores are within the supported scope.

The adapter stages both native databases and blobs beneath a fresh sibling, closes
all handles, reopens and compares native canonical records/roots/bytes, then publishes
the directory to an absent target. This is not a transaction across two databases.
Failures quarantine the stage with a receipt; historical outputs are not overwritten.
An exact repeat inventories all represented native records and blobs and returns
`IDEMPOTENT_NOOP` without changing profile file hashes. Conflicts/extra represented
records or blobs are refused; arbitrary populated-profile merging is unsupported.

`COMPLETE` means only this selected fixture's verified round-trip. **HZ-045 remains
PARTIAL and G6 NOT ACCEPTED**. Next expansion must explicitly represent project
history, business/preferences/account state, then prove supported cross-platform
and desktop migration/account reauthorization. No bootable-Linux completion follows
from these CPU fixture tests.

## 7. Version2 native selected-state extension (fixture acceptance pending root review)

Separate `portable_bundle_v2.py` / `portable_migration_v2.py` preserve v1 files/API.
The v2 envelope contains the validated v1 core, populated project details and all
five represented history categories, active-project preference, explicit settings
presence/value and attachment extraction status/text. Exact fields are listed in
the approved 2026-09-13 native-migration-v2 design (`docs/superpowers/plans/2026-09-13-hz045-native-migration-v2-design.md` — **lost in the 2026-09-24 archive incident**, listed in `docs/archive/OLD_DOCS_2026-09-24.zip` `MANIFEST.txt` as unrecoverable; its summary is preserved inline below). Images, successful text and
failed document extraction are positive native round-trip fixtures; migration never
invokes extraction. Reservation-bearing source state remains non-quiescent.

Settings retrieval uses explicit `{logical_root_id: "profile", relative_path: ...}`;
the supplied destination profile defines that root. Strict SettingsStore methods
do not default malformed data, repair unavailable model routes or start a model.
Historical retrieval paths use logical project roots; source paths outside their
selected project root need explicit root-selection design expansion, not basename
guessing. Other selected native content remains untouched and non-executable.

Original verified_current values remain in a hashed ledger, while target history
currentness is0. Readback first verifies materialized fields, then reverses only
the ledger-authorized transformations and requires original bundle equality.
Exact settings, extraction text, every represented native row and blob are included
in repeat/conflict checks. Business WorkStore authority/history and real cross-OS
migration remain required subsequent work; HZ045 remains PARTIAL/G6 NOT ACCEPTED.
