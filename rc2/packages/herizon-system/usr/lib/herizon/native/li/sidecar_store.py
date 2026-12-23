"""Durable SQLite ledger for the sidecar plane plus the agent protected state.

WorkStore conventions are reused deliberately (spec section 7.6): a
canonical-JSON request digest, a unique request key that refuses a changed
payload, append-only event rows, artifact rows carrying path/sha256/bytes, and
startup recovery that marks interrupted effects uncertain instead of replaying
them. work_store.py is not imported because its schema is bound to desktop
goals and file transactions; these tables are the cluster-shaped equivalents
with an atomic single-winner claim.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import re
import secrets
import sqlite3
import time
import uuid
from pathlib import Path

from li.sidecar_protocol import (
    METRIC_NAMES,
    MAX_ARTIFACT_CHUNK_BYTES,
    ProtocolError,
    ROLE_CONTROLLER,
    ROLE_OPERATOR,
    ROLE_WORKER,
    canonical_json,
    identity_uri as expected_identity_uri,
    is_id,
    parse_identity_uri,
    validate_artifacts,
    validate_params,
)
from li import sidecar_protocol as protocol

REQUEST_KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}")
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9._:-]{16,128}")
DIGEST = re.compile(r"[0-9a-f]{64}")
DEFAULT_TOKEN_TTL_SECONDS = 120.0
DEFAULT_CLAIM_LEASE_SECONDS = 30.0
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 5.0
DEFAULT_CREDENTIAL_TTL_SECONDS = 3_600.0
MAX_ARTIFACT_ROWS = 32
# Matches the existing agent's default bounded artifact-byte policy.
DEFAULT_MAX_ARTIFACT_BYTES = 4_194_304

TERMINAL_STATES = frozenset({"completed", "failed", "cancelled", "deadline_exceeded", "refused"})
OPEN_STATES = frozenset({"dispatched", "claimed", "acknowledged", "running", "uncertain"})

# A retried result resends the same durable outcome; the clock it reports is not part of
# the outcome's identity, so it stays out of the conflict digest and out of idempotency.
_RESULT_TIMING_FIELDS = ("started_at", "finished_at")


class LedgerRefusal(RuntimeError):
    """A durable-state rule that refuses an effect; never a silent no-op."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _new_id() -> str:
    return str(uuid.uuid4())


def _moment(now: float | None) -> float:
    return time.time() if now is None else float(now)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class SidecarLedger:
    """Controller-side durable device, credential, job, result and audit ledger."""

    def __init__(self, path: Path, *, max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES):
        if not isinstance(max_artifact_bytes, int) or isinstance(max_artifact_bytes, bool) or max_artifact_bytes <= 0:
            raise ValueError("max_artifact_bytes must be a positive integer")
        self.max_artifact_bytes = max_artifact_bytes
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(_SCHEMA)

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _json(value, label: str) -> str:
        try:
            return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise ValueError(f"{label} must be strict JSON serializable") from error

    @staticmethod
    def _decoded(row: sqlite3.Row, source: str, target: str) -> dict:
        result = dict(row)
        result[target] = json.loads(result.pop(source))
        return result

    def _audit(self, db, actor_role: str, actor_id: str, operation: str, target_id: str | None,
               details: dict, moment: float) -> None:
        if actor_role not in {ROLE_OPERATOR, ROLE_WORKER, ROLE_CONTROLLER}:
            raise LedgerRefusal("unauthorized_role", str(actor_role))
        if not isinstance(actor_id, str) or not actor_id.strip():
            raise ValueError("Audit actor id must not be empty")
        details_json = self._json(details, "Audit details")
        db.execute(
            """INSERT INTO sidecar_audit(actor_role,actor_id,operation,target_id,details_json,
                                         details_sha256,created_at) VALUES(?,?,?,?,?,?,?)""",
            (actor_role, actor_id, operation, target_id, details_json, _digest(details_json), moment),
        )

    def _event(self, db, job_id: str, device_id: str | None, phase: str, message: str,
               details: dict, moment: float) -> None:
        if not is_id(job_id):
            raise ValueError("Job id must be a stable UUID")
        details_json = self._json(details, "Job event details")
        db.execute(
            """INSERT INTO sidecar_job_events(job_id,device_id,phase,message,details_json,
                                              details_sha256,created_at) VALUES(?,?,?,?,?,?,?)""",
            (job_id, device_id, phase, message, details_json, _digest(details_json), moment),
        )

    def _job(self, db, job_id: str) -> dict:
        row = db.execute("SELECT * FROM sidecar_jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise KeyError("Unknown sidecar job")
        return self._decoded(row, "payload_json", "payload")

    def _active_credential(self, db, subject_uri: str) -> dict | None:
        row = db.execute(
            "SELECT * FROM sidecar_credentials WHERE identity_uri=? AND status='active'", (subject_uri,)
        ).fetchone()
        return dict(row) if row is not None else None

    # --------------------------------------------------------------- device registry
    def register_device(self, *, operator_id: str, device_id: str, device_class: str,
                        state_persisted: bool, now: float | None = None) -> dict:
        if not is_id(device_id):
            raise ValueError("Device id must be a stable UUID")
        if device_class not in {"persistent", "diskless"}:
            raise ValueError("Device class must be persistent or diskless")
        moment = _moment(now)
        with self.connect() as db:
            existing = db.execute("SELECT * FROM sidecar_devices WHERE device_id=?", (device_id,)).fetchone()
            if existing is not None:
                if existing["device_class"] != device_class:
                    raise LedgerRefusal("duplicate_conflict", "device class is already registered")
                return dict(existing)
            db.execute(
                """INSERT INTO sidecar_devices(device_id,device_class,state_persisted,status,
                                               enrolled_at,last_seen_at,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (device_id, device_class, 1 if state_persisted else 0, "registered", None, None, moment, moment),
            )
            self._audit(db, ROLE_OPERATOR, operator_id, "register_device", device_id,
                        {"device_class": device_class, "state_persisted": bool(state_persisted)}, moment)
            return dict(db.execute("SELECT * FROM sidecar_devices WHERE device_id=?", (device_id,)).fetchone())

    def device(self, device_id: str) -> dict:
        with self.connect() as db:
            row = db.execute("SELECT * FROM sidecar_devices WHERE device_id=?", (device_id,)).fetchone()
            if row is None:
                raise KeyError("Unknown sidecar device")
            result = dict(row)
            runtime = db.execute("SELECT * FROM sidecar_runtime_inventory WHERE device_id=?",
                                 (device_id,)).fetchone()
            if runtime is None:
                result["runtime_inventory"] = {"source": "no_report", "collected_at": None,
                                                "session_id": None, "sequence": None, "report": None}
            else:
                result["runtime_inventory"] = {"source": "agent_report",
                                                "collected_at": runtime["collected_at"],
                                                "session_id": runtime["session_id"],
                                                "sequence": runtime["sequence"],
                                                "report": json.loads(runtime["report_json"])}
            return result

    def record_runtime_report(self, report: dict, *, authenticated_device_id: str,
                              authenticated_session_id: str, now: float | None = None) -> dict:
        """Persist a closed report only for the exact authenticated device/session."""
        report = protocol.validate(report)
        if report["kind"] != "runtime_report":
            raise LedgerRefusal("wrong_direction", "runtime report expected")
        if (report["device_id"] != authenticated_device_id
                or report["session_id"] != authenticated_session_id):
            raise LedgerRefusal("identity_mismatch", "runtime report is not bound to this authenticated session")
        moment = _moment(now)
        report_json = self._json(report, "Runtime report")
        report_digest = _digest(report_json)
        with self.connect() as db:
            device = db.execute("SELECT status FROM sidecar_devices WHERE device_id=?",
                                (authenticated_device_id,)).fetchone()
            if device is None:
                raise LedgerRefusal("unregistered_device", authenticated_device_id)
            if device["status"] != "enrolled":
                raise LedgerRefusal("credential_revoked", f"device status is {device['status']}")
            previous = db.execute("SELECT * FROM sidecar_runtime_inventory WHERE device_id=?",
                                  (authenticated_device_id,)).fetchone()
            if previous is not None and previous["session_id"] == authenticated_session_id:
                if report["sequence"] == previous["sequence"]:
                    if report_digest != previous["report_sha256"]:
                        raise LedgerRefusal("duplicate_conflict", "runtime sequence was reused with different facts")
                    return {"device_id": authenticated_device_id, "session_id": authenticated_session_id,
                            "sequence": report["sequence"], "collected_at": previous["collected_at"],
                            "duplicate": True}
                if report["sequence"] < previous["sequence"]:
                    raise LedgerRefusal("duplicate_conflict", "runtime report sequence regressed")
            db.execute("""INSERT INTO sidecar_runtime_inventory(device_id,session_id,sequence,
                         report_json,report_sha256,collected_at) VALUES(?,?,?,?,?,?)
                         ON CONFLICT(device_id) DO UPDATE SET session_id=excluded.session_id,
                         sequence=excluded.sequence,report_json=excluded.report_json,
                         report_sha256=excluded.report_sha256,collected_at=excluded.collected_at""",
                       (authenticated_device_id, authenticated_session_id, report["sequence"],
                        report_json, report_digest, moment))
        return {"device_id": authenticated_device_id, "session_id": authenticated_session_id,
                "sequence": report["sequence"], "collected_at": moment, "duplicate": False}

    def list_devices(self) -> list[dict]:
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM sidecar_devices ORDER BY created_at")]

    # ------------------------------------------------------------------- enrollment
    def issue_enrollment_token(self, *, operator_id: str, device_id: str,
                               ttl_seconds: float = DEFAULT_TOKEN_TTL_SECONDS,
                               token: str | None = None, now: float | None = None) -> dict:
        """Return the token in clear text once; only its digest is stored."""
        if not is_id(device_id):
            raise ValueError("Device id must be a stable UUID")
        if not isinstance(ttl_seconds, (int, float)) or not 0 < float(ttl_seconds) <= 900:
            raise ValueError("Enrollment token TTL must be greater than zero and at most 900 seconds")
        if token is not None and TOKEN_PATTERN.fullmatch(token) is None:
            raise ValueError("Enrollment token is malformed")
        moment = _moment(now)
        plaintext = token or secrets.token_urlsafe(24)
        if TOKEN_PATTERN.fullmatch(plaintext) is None:
            plaintext = plaintext.replace("/", "-")
        token_digest = _digest(plaintext)
        with self.connect() as db:
            row = db.execute("SELECT device_id,status FROM sidecar_devices WHERE device_id=?",
                             (device_id,)).fetchone()
            if row is None:
                raise LedgerRefusal("unregistered_device", device_id)
            if row["status"] == "revoked":
                raise LedgerRefusal("credential_revoked", "device enrollment is revoked")
            db.execute(
                """INSERT INTO sidecar_enrollment_tokens(token_id,device_id,token_sha256,issued_at,
                                                         expires_at,issued_by_operator)
                   VALUES(?,?,?,?,?,?)""",
                (_new_id(), device_id, token_digest, moment, moment + float(ttl_seconds), operator_id),
            )
            self._audit(db, ROLE_OPERATOR, operator_id, "issue_enrollment_token", device_id,
                        {"ttl_seconds": float(ttl_seconds), "token_sha256": token_digest}, moment)
        return {"device_id": device_id, "token": plaintext, "expires_at": moment + float(ttl_seconds)}

    def enroll(self, *, device_id: str, enrollment_token: str, fingerprint: str,
               device_class: str, state_persisted: bool, hardware: dict,
               credential_ttl_seconds: float = DEFAULT_CREDENTIAL_TTL_SECONDS,
               now: float | None = None) -> dict:
        """Consume the one-use token and bind a worker credential to the registered device."""
        if DIGEST.fullmatch(fingerprint or "") is None:
            raise LedgerRefusal("invalid_value", "credential fingerprint must be a sha256 hex digest")
        if TOKEN_PATTERN.fullmatch(enrollment_token or "") is None:
            raise LedgerRefusal("invalid_value", "enrollment token is malformed")
        moment = _moment(now)
        identity = expected_identity_uri(ROLE_WORKER, device_id)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            device = db.execute("SELECT * FROM sidecar_devices WHERE device_id=?", (device_id,)).fetchone()
            if device is None:
                raise LedgerRefusal("unregistered_device", device_id)
            if device["status"] == "revoked":
                raise LedgerRefusal("credential_revoked", "device enrollment is revoked")
            if device["device_class"] != device_class:
                raise LedgerRefusal("duplicate_conflict", "device class does not match registration")
            if bool(device["state_persisted"]) != bool(state_persisted):
                raise LedgerRefusal("duplicate_conflict", "persisted-state capability does not match registration")
            token_row = db.execute("SELECT * FROM sidecar_enrollment_tokens WHERE token_sha256=?",
                                   (_digest(enrollment_token),)).fetchone()
            if token_row is None:
                raise LedgerRefusal("invalid_value", "enrollment token is unknown")
            if token_row["consumed_at"] is not None:
                raise LedgerRefusal("duplicate_conflict", "enrollment token is already consumed")
            if token_row["expires_at"] <= moment:
                raise LedgerRefusal("credential_expired", "enrollment token is expired")
            if token_row["device_id"] != device_id:
                raise LedgerRefusal("identity_mismatch", "enrollment token is bound to another device")
            active = self._active_credential(db, identity)
            generation = 1 if active is None else active["generation"] + 1
            replay = active is not None and active["fingerprint"] == fingerprint
            if active is not None and not replay:
                if not (device_class == "diskless" and not state_persisted):
                    raise LedgerRefusal("duplicate_conflict",
                                        "device holds an active credential; rotation is the operator path")
                db.execute("UPDATE sidecar_credentials SET status='rotated',revoked_at=? WHERE fingerprint=?",
                           (moment, active["fingerprint"]))
            if not replay:
                db.execute(
                    """INSERT INTO sidecar_credentials(fingerprint,device_id,identity_uri,role,issued_at,
                                                       expires_at,status,generation,issued_by_operator,revoked_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (fingerprint, device_id, identity, ROLE_WORKER, moment,
                     moment + float(credential_ttl_seconds), "active", generation,
                     token_row["issued_by_operator"], None),
                )
            db.execute(
                """UPDATE sidecar_enrollment_tokens SET consumed_at=?,consumed_by_fingerprint=?
                   WHERE token_id=? AND consumed_at IS NULL""",
                (moment, fingerprint, token_row["token_id"]),
            )
            if db.execute("SELECT changes()").fetchone()[0] != 1:
                raise LedgerRefusal("duplicate_conflict", "enrollment token is already consumed")
            db.execute("UPDATE sidecar_devices SET status='enrolled',enrolled_at=?,last_seen_at=?,updated_at=? "
                       "WHERE device_id=?", (moment, moment, moment, device_id))
            self._audit(db, ROLE_OPERATOR, token_row["issued_by_operator"], "enroll_device", device_id,
                        {"fingerprint": fingerprint, "identity_uri": identity, "generation": generation,
                         "hardware": hardware, "token_consumed": True, "replayed_credential": replay}, moment)
        return {"device_id": device_id, "fingerprint": fingerprint, "identity_uri": identity,
                "issued_at": moment, "expires_at": moment + float(credential_ttl_seconds),
                "generation": generation, "replayed_credential": replay}

    def issue_operator_credential(self, *, operator_id: str, subject_operator_id: str,
                                 fingerprint: str, ttl_seconds: float = DEFAULT_CREDENTIAL_TTL_SECONDS,
                                 now: float | None = None) -> dict:
        """Operator credentials are a distinct role from worker credentials."""
        if DIGEST.fullmatch(fingerprint or "") is None:
            raise LedgerRefusal("invalid_value", "credential fingerprint must be a sha256 hex digest")
        moment = _moment(now)
        identity = expected_identity_uri(ROLE_OPERATOR, subject_operator_id)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            active = self._active_credential(db, identity)
            generation = 1 if active is None else active["generation"] + 1
            if active is not None:
                db.execute("UPDATE sidecar_credentials SET status='rotated',revoked_at=? WHERE fingerprint=?",
                           (moment, active["fingerprint"]))
            db.execute(
                """INSERT INTO sidecar_credentials(fingerprint,device_id,identity_uri,role,issued_at,
                                                   expires_at,status,generation,issued_by_operator,revoked_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (fingerprint, None, identity, ROLE_OPERATOR, moment, moment + float(ttl_seconds),
                 "active", generation, operator_id, None),
            )
            self._audit(db, ROLE_OPERATOR, operator_id, "issue_operator_credential", subject_operator_id,
                        {"fingerprint": fingerprint, "identity_uri": identity, "generation": generation}, moment)
        return {"fingerprint": fingerprint, "identity_uri": identity, "role": ROLE_OPERATOR,
                "generation": generation, "expires_at": moment + float(ttl_seconds)}

    def credential(self, fingerprint: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM sidecar_credentials WHERE fingerprint=?", (fingerprint,)).fetchone()
            return dict(row) if row is not None else None

    def authorize_credential(self, *, fingerprint: str, role: str = ROLE_WORKER,
                             subject_id: str | None = None, now: float | None = None) -> dict:
        """Reject unknown, revoked, rotated, expired or role-mismatched credentials."""
        if DIGEST.fullmatch(fingerprint or "") is None:
            raise LedgerRefusal("identity_mismatch", "presented credential is malformed")
        moment = _moment(now)
        with self.connect() as db:
            row = db.execute("SELECT * FROM sidecar_credentials WHERE fingerprint=?", (fingerprint,)).fetchone()
            if row is None:
                raise LedgerRefusal("identity_mismatch", "credential is not registered")
            if row["status"] == "revoked":
                raise LedgerRefusal("credential_revoked", "credential is revoked")
            if row["status"] == "rotated":
                raise LedgerRefusal("credential_revoked", "credential was replaced by rotation")
            if row["status"] != "active":
                raise LedgerRefusal("credential_expired", f"credential status is {row['status']}")
            if row["expires_at"] <= moment:
                db.execute("UPDATE sidecar_credentials SET status='expired' WHERE fingerprint=?", (fingerprint,))
                raise LedgerRefusal("credential_expired", "credential is past its expiry")
            if row["role"] != role:
                raise LedgerRefusal("unauthorized_role", f"credential role is {row['role']}")
            registered = parse_identity_uri(row["identity_uri"])
            if registered is None or registered[0] != role:
                raise LedgerRefusal("identity_mismatch", "credential identity URI is malformed")
            if subject_id is not None and registered[1] != subject_id:
                raise LedgerRefusal("identity_mismatch",
                                    f"credential identity {registered[1]} is not {subject_id}")
            if role == ROLE_WORKER:
                device = db.execute("SELECT status FROM sidecar_devices WHERE device_id=?",
                                    (registered[1],)).fetchone()
                if device is None:
                    raise LedgerRefusal("unregistered_device", registered[1])
                if device["status"] != "enrolled":
                    raise LedgerRefusal("credential_revoked", f"device status is {device['status']}")
                if row["device_id"] != registered[1]:
                    raise LedgerRefusal("identity_mismatch", "credential row and identity URI disagree")
            return dict(row)

    def revoke_credential(self, *, operator_id: str, fingerprint: str, now: float | None = None) -> dict:
        moment = _moment(now)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sidecar_credentials WHERE fingerprint=?", (fingerprint,)).fetchone()
            if row is None:
                raise KeyError("Unknown credential")
            db.execute("UPDATE sidecar_credentials SET status='revoked',revoked_at=? WHERE fingerprint=?",
                       (moment, fingerprint))
            if row["device_id"] is not None:
                db.execute("UPDATE sidecar_devices SET status='revoked',updated_at=? WHERE device_id=?",
                           (moment, row["device_id"]))
                db.execute("""UPDATE sidecar_jobs SET reconcile_required=1,updated_at=?
                              WHERE claimed_by=? AND state IN ('dispatched','claimed')""",
                           (moment, row["device_id"]))
            self._audit(db, ROLE_OPERATOR, operator_id, "revoke_credential",
                        row["device_id"] or fingerprint,
                        {"fingerprint": fingerprint, "role": row["role"]}, moment)
            return dict(db.execute("SELECT * FROM sidecar_credentials WHERE fingerprint=?",
                                   (fingerprint,)).fetchone())

    def rotate_credential(self, *, operator_id: str, device_id: str, fingerprint: str,
                          ttl_seconds: float = DEFAULT_CREDENTIAL_TTL_SECONDS,
                          now: float | None = None) -> dict:
        """Rotation closes the previous active credential before the new one opens."""
        if DIGEST.fullmatch(fingerprint or "") is None:
            raise LedgerRefusal("invalid_value", "credential fingerprint must be a sha256 hex digest")
        moment = _moment(now)
        identity = expected_identity_uri(ROLE_WORKER, device_id)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            device = db.execute("SELECT * FROM sidecar_devices WHERE device_id=?", (device_id,)).fetchone()
            if device is None:
                raise LedgerRefusal("unregistered_device", device_id)
            active = self._active_credential(db, identity)
            generation = 1 if active is None else active["generation"] + 1
            if active is not None:
                db.execute("UPDATE sidecar_credentials SET status='rotated',revoked_at=? WHERE fingerprint=?",
                           (moment, active["fingerprint"]))
            db.execute(
                """INSERT INTO sidecar_credentials(fingerprint,device_id,identity_uri,role,issued_at,
                                                   expires_at,status,generation,issued_by_operator,revoked_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (fingerprint, device_id, identity, ROLE_WORKER, moment, moment + float(ttl_seconds),
                 "active", generation, operator_id, None),
            )
            db.execute("UPDATE sidecar_devices SET updated_at=? WHERE device_id=?", (moment, device_id))
            self._audit(db, ROLE_OPERATOR, operator_id, "rotate_credential", device_id,
                        {"previous_fingerprint": None if active is None else active["fingerprint"],
                         "fingerprint": fingerprint, "generation": generation}, moment)
        return {"device_id": device_id, "fingerprint": fingerprint, "generation": generation,
                "identity_uri": identity,
                "previous_fingerprint": None if active is None else active["fingerprint"]}

    def heartbeat(self, *, device_id: str, metrics: dict, sequence: int,
                  now: float | None = None) -> dict:
        moment = _moment(now)
        merged = {name: "unknown" for name in METRIC_NAMES}
        merged.update(metrics or {})
        metrics_json = self._json(merged, "Heartbeat metrics")
        with self.connect() as db:
            device = db.execute("SELECT * FROM sidecar_devices WHERE device_id=?", (device_id,)).fetchone()
            if device is None:
                raise LedgerRefusal("unregistered_device", device_id)
            if device["status"] != "enrolled":
                raise LedgerRefusal("credential_revoked", f"device status is {device['status']}")
            db.execute(
                """INSERT OR REPLACE INTO sidecar_device_metrics(device_id,metrics_json,metrics_sha256,
                                                                sequence,collected_at) VALUES(?,?,?,?,?)""",
                (device_id, metrics_json, _digest(metrics_json), int(sequence), moment),
            )
            db.execute("UPDATE sidecar_devices SET last_seen_at=?,updated_at=? WHERE device_id=?",
                       (moment, moment, device_id))
        return {"device_id": device_id, "sequence": int(sequence), "metrics": merged, "collected_at": moment}

    def metrics(self, device_id: str) -> dict:
        """Unknown stays unknown: absent sources read back as 'unknown', never invented."""
        with self.connect() as db:
            row = db.execute("SELECT * FROM sidecar_device_metrics WHERE device_id=?", (device_id,)).fetchone()
        if row is None:
            return {"device_id": device_id, "collected_at": None, "sequence": None,
                    "metrics": {name: "unknown" for name in METRIC_NAMES}, "source": "no_report"}
        return {"device_id": device_id, "collected_at": row["collected_at"], "sequence": row["sequence"],
                "metrics": json.loads(row["metrics_json"]), "source": "agent_report"}

    # -------------------------------------------------------------------------- jobs
    def dispatch(self, *, operator_id: str, request_key: str, template_id: str, params: dict,
                 deadline_seconds: float, job_id: str | None = None, target_device_id: str | None = None,
                 now: float | None = None) -> tuple[dict, bool]:
        """Idempotent dispatch: same key and payload replays, changed payload refuses."""
        if not isinstance(request_key, str) or REQUEST_KEY.fullmatch(request_key) is None:
            raise ValueError("Job request key must match [A-Za-z0-9._:-]{1,128}")
        if not isinstance(template_id, str) or REQUEST_KEY.fullmatch(template_id) is None:
            raise ValueError("Workload template id is malformed")
        params = validate_params(params)
        if not isinstance(deadline_seconds, (int, float)) or not 0 < float(deadline_seconds) <= 86_400:
            raise ValueError("Job deadline must be a finite positive number of seconds")
        if job_id is not None and not is_id(job_id):
            raise ValueError("Job id must be a stable UUID")
        if target_device_id is not None and not is_id(target_device_id):
            raise ValueError("Target device id must be a stable UUID")
        params_json = self._json(params, "Job params")
        payload = {"request_key": request_key, "template_id": template_id, "params": params_json,
                   "deadline_seconds": float(deadline_seconds), "target_device_id": target_device_id}
        payload_json = self._json(payload, "Job payload")
        payload_sha256 = _digest(payload_json)
        moment = _moment(now)
        with self.connect() as db:
            existing = db.execute("SELECT job_id,payload_sha256 FROM sidecar_jobs WHERE request_key=?",
                                  (request_key,)).fetchone()
            if existing is not None:
                if existing["payload_sha256"] != payload_sha256:
                    raise LedgerRefusal("duplicate_conflict", "request key is already bound to different work")
                return self._job(db, existing["job_id"]), False
            identifier = job_id or _new_id()
            try:
                db.execute(
                    """INSERT INTO sidecar_jobs(job_id,request_key,payload_json,payload_sha256,template_id,
                                                params_json,params_sha256,state,target_device_id,deadline_at,
                                                created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (identifier, request_key, payload_json, payload_sha256, template_id, params_json,
                     _digest(params_json), "dispatched", target_device_id, moment + float(deadline_seconds),
                     moment, moment),
                )
            except sqlite3.IntegrityError:
                existing = db.execute("SELECT job_id,payload_sha256 FROM sidecar_jobs WHERE request_key=?",
                                      (request_key,)).fetchone()
                if existing is None:
                    raise
                if existing["payload_sha256"] != payload_sha256:
                    raise LedgerRefusal("duplicate_conflict",
                                        "request key is already bound to different work") from None
                return self._job(db, existing["job_id"]), False
            self._event(db, identifier, target_device_id, "dispatched",
                        "Job dispatched to the sidecar plane",
                        {"request_key": request_key, "template_id": template_id, "params": params_json,
                         "payload_sha256": payload_sha256}, moment)
            self._audit(db, ROLE_OPERATOR, operator_id, "dispatch_job", identifier,
                        {"request_key": request_key, "template_id": template_id,
                         "payload_sha256": payload_sha256}, moment)
            return self._job(db, identifier), True

    def job(self, job_id: str) -> dict:
        with self.connect() as db:
            return self._job(db, job_id)

    def list_jobs(self, *, states: tuple[str, ...] | None = None) -> list[dict]:
        with self.connect() as db:
            if states:
                placeholders = ",".join("?" for _ in states)
                rows = db.execute(f"SELECT job_id FROM sidecar_jobs WHERE state IN ({placeholders}) "
                                  "ORDER BY created_at", tuple(states))
            else:
                rows = db.execute("SELECT job_id FROM sidecar_jobs ORDER BY created_at")
            return [self._job(db, row["job_id"]) for row in rows]

    def open_jobs(self) -> list[dict]:
        return self.list_jobs(states=tuple(sorted(OPEN_STATES)))

    def dispatch_offers(self, *, device_id: str, limit: int = 64,
                        now: float | None = None) -> list[dict]:
        """Return a bounded batch of eligible unclaimed jobs for one worker session."""
        if not is_id(device_id):
            raise LedgerRefusal("identity_mismatch", "dispatch offer device id must be a stable UUID")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 64:
            raise ValueError("dispatch offer limit must be an integer from 1 through 64")
        moment = _moment(now)
        with self.connect() as db:
            rows = db.execute(
                """SELECT job_id FROM sidecar_jobs
                   WHERE state='dispatched' AND deadline_at>?
                     AND (target_device_id IS NULL OR target_device_id=?)
                   ORDER BY created_at,job_id LIMIT ?""",
                (moment, device_id, limit),
            ).fetchall()
            return [self._job(db, row["job_id"]) for row in rows]

    def claim(self, *, job_id: str, device_id: str, lease_seconds: float = DEFAULT_CLAIM_LEASE_SECONDS,
              now: float | None = None) -> dict:
        """One IMMEDIATE transaction admits exactly one claimant."""
        if not is_id(job_id) or not is_id(device_id):
            raise LedgerRefusal("identity_mismatch", "claim ids must be stable UUIDs")
        if not isinstance(lease_seconds, (int, float)) or not 0 < float(lease_seconds) <= 3_600:
            raise ValueError("Claim lease must be a finite positive number of seconds")
        moment = _moment(now)
        denial = {"granted": False, "job_id": job_id, "device_id": device_id}
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sidecar_jobs WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                raise LedgerRefusal("unknown_job", job_id)
            if row["reconcile_required"] or row["state"] == "uncertain":
                return {**denial, "reason": "reconcile_hold"}
            if row["target_device_id"] not in (None, device_id):
                return {**denial, "reason": "foreign_device"}
            if row["deadline_at"] <= moment:
                return {**denial, "reason": "expired"}
            if row["state"] in TERMINAL_STATES:
                return {**denial, "reason": "not_dispatched"}
            holder, expires, claim_id = row["claimed_by"], row["claim_expires_at"], row["claim_id"]
            if row["state"] in {"acknowledged", "running"}:
                # Acknowledged execution stays with its owner; it is never handed to a racing agent.
                if holder != device_id:
                    return {**denial, "reason": "lease_held"}
                return {"granted": True, "job": self._job(db, job_id), "claim_id": claim_id,
                        "claim_expires_at": expires, "replayed": True}
            if row["state"] == "claimed" and holder == device_id:
                return {"granted": True, "job": self._job(db, job_id), "claim_id": claim_id,
                        "claim_expires_at": expires, "replayed": True}
            if holder is not None and holder != device_id and expires is not None and expires > moment:
                return {**denial, "reason": "lease_held"}
            new_claim = _new_id()
            cursor = db.execute(
                """UPDATE sidecar_jobs SET state='claimed',claimed_by=?,claim_id=?,claim_expires_at=?,
                                          updated_at=?
                   WHERE job_id=? AND state IN ('dispatched','claimed') AND (
                       (claimed_by IS NULL AND state='dispatched')
                       OR (claimed_by=? AND state='claimed')
                       OR (claim_expires_at IS NOT NULL AND claim_expires_at<=?))""",
                (device_id, new_claim, moment + float(lease_seconds), moment, job_id, device_id, moment),
            )
            if cursor.rowcount != 1:
                current = db.execute("SELECT claimed_by,claim_expires_at FROM sidecar_jobs WHERE job_id=?",
                                     (job_id,)).fetchone()
                reason = "lease_held" if current["claimed_by"] not in (None, device_id) else "not_dispatched"
                return {**denial, "reason": reason}
            db.execute(
                """INSERT INTO sidecar_job_claims(claim_id,job_id,device_id,granted_at,expires_at,state)
                   VALUES(?,?,?,?,?,?)""",
                (new_claim, job_id, device_id, moment, moment + float(lease_seconds), "claimed"),
            )
            self._event(db, job_id, device_id, "claimed", "Atomic claim granted",
                        {"claim_id": new_claim, "lease_seconds": float(lease_seconds)}, moment)
            self._audit(db, ROLE_WORKER, device_id, "claim_job", job_id,
                        {"claim_id": new_claim, "lease_seconds": float(lease_seconds)}, moment)
            return {"granted": True, "job": self._job(db, job_id), "claim_id": new_claim,
                    "claim_expires_at": moment + float(lease_seconds), "replayed": False}

    def _owned(self, db, job_id: str, device_id: str, claim_id: str) -> dict:
        row = db.execute("SELECT * FROM sidecar_jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise LedgerRefusal("unknown_job", job_id)
        if row["claimed_by"] != device_id or row["claim_id"] != claim_id:
            raise LedgerRefusal("foreign_device", "claim belongs to another sidecar")
        if row["state"] == "uncertain":
            raise LedgerRefusal("reconcile_hold", "job is held for reconciliation")
        return dict(row)

    def persist_ack(self, *, job_id: str, device_id: str, claim_id: str, argv_sha256: str,
                    now: float | None = None) -> dict:
        """Ledger acknowledgment; the caller must not start work before this returns."""
        if DIGEST.fullmatch(argv_sha256 or "") is None:
            raise LedgerRefusal("invalid_value", "argv digest must be sha256 hex")
        moment = _moment(now)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._owned(db, job_id, device_id, claim_id)
            if row["state"] == "claimed" and row["claim_expires_at"] is not None \
                    and row["claim_expires_at"] <= moment:
                raise LedgerRefusal("expired", "claim lease expired before acknowledgment")
            if row["state"] in {"acknowledged", "running"}:
                if row["argv_sha256"] != argv_sha256:
                    raise LedgerRefusal("duplicate_conflict",
                                        "job was acknowledged with a different argv digest")
                return {**self._job(db, job_id), "duplicated": True}
            if row["state"] != "claimed":
                raise LedgerRefusal("not_dispatched", f"job state is {row['state']}")
            db.execute("""UPDATE sidecar_jobs SET state='acknowledged',argv_sha256=?,ack_persisted_at=?,
                                  updated_at=? WHERE job_id=?""",
                       (argv_sha256, moment, moment, job_id))
            db.execute("UPDATE sidecar_job_claims SET state='acked',acked_at=? WHERE claim_id=?",
                       (moment, claim_id))
            self._event(db, job_id, device_id, "acknowledged",
                        "Execution acknowledged before dispatch/start",
                        {"argv_sha256": argv_sha256, "claim_id": claim_id}, moment)
            self._audit(db, ROLE_WORKER, device_id, "execution_ack", job_id,
                        {"claim_id": claim_id, "argv_sha256": argv_sha256}, moment)
            return {**self._job(db, job_id), "duplicated": False}

    def note_started(self, *, job_id: str, device_id: str, claim_id: str, started_at: float,
                     now: float | None = None) -> dict:
        moment = _moment(now)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._owned(db, job_id, device_id, claim_id)
            if row["state"] == "running":
                return self._job(db, job_id)
            if row["state"] != "acknowledged":
                raise LedgerRefusal("not_dispatched", "execution may only start after a persisted acknowledgment")
            db.execute("UPDATE sidecar_jobs SET state='running',started_at=?,updated_at=? WHERE job_id=?",
                       (started_at, moment, job_id))
            db.execute("UPDATE sidecar_job_claims SET state='running' WHERE claim_id=?", (claim_id,))
            self._event(db, job_id, device_id, "running", "Owned workload started",
                        {"started_at": started_at}, moment)
            return self._job(db, job_id)

    def note_progress(self, *, job_id: str, device_id: str, claim_id: str, phase: str,
                      stdout_bytes: float, now: float | None = None) -> dict:
        """First progress report promotes an acknowledged job to running, then only appends."""
        moment = _moment(now)
        if not isinstance(phase, str) or not phase.strip() or len(phase) > 512:
            raise ValueError("Progress phase must be short text")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._owned(db, job_id, device_id, claim_id)
            if row["state"] == "acknowledged":
                db.execute("UPDATE sidecar_jobs SET state='running',started_at=?,updated_at=? WHERE job_id=?",
                           (moment, moment, job_id))
                db.execute("UPDATE sidecar_job_claims SET state='running' WHERE claim_id=?", (claim_id,))
                self._event(db, job_id, device_id, "running", "Owned workload started",
                            {"started_at": moment, "phase": phase}, moment)
            else:
                self._event(db, job_id, device_id, row["state"], "Progress reported",
                            {"phase": phase, "stdout_bytes": stdout_bytes}, moment)
            return self._job(db, job_id)

    def record_result(self, *, job_id: str, device_id: str, claim_id: str, result_id: str, outcome: str,
                      exit_code: int | None, started_at: float | None, finished_at: float,
                      stdout_sha256: str, stderr_sha256: str, artifacts: list[dict],
                      now: float | None = None, require_artifact_bytes: bool = False) -> tuple[dict, bool]:
        """Idempotent result recording; a changed payload for one job refuses."""
        if outcome not in {"completed", "failed", "cancelled", "deadline_exceeded", "refused"}:
            raise LedgerRefusal("invalid_value", f"unknown outcome {outcome}")
        if not is_id(result_id):
            raise LedgerRefusal("identity_mismatch", "result id must be a stable UUID")
        for digest in (stdout_sha256, stderr_sha256):
            if DIGEST.fullmatch(digest or "") is None:
                raise LedgerRefusal("invalid_value", "output digest must be sha256 hex")
        try:
            artifacts = validate_artifacts(artifacts)
        except ProtocolError as error:
            raise LedgerRefusal("invalid_value", f"artifact rows: {error.detail}") from error
        if len(artifacts) > MAX_ARTIFACT_ROWS:
            raise LedgerRefusal("frame_too_large", "too many artifact rows")
        payload = {"job_id": job_id, "device_id": device_id, "claim_id": claim_id, "result_id": result_id,
                   "outcome": outcome, "exit_code": exit_code, "started_at": started_at,
                   "finished_at": finished_at, "stdout_sha256": stdout_sha256, "stderr_sha256": stderr_sha256,
                   "artifacts": sorted(artifacts, key=lambda item: item["path"])}
        payload_json = self._json(payload, "Job result")
        identity = {name: value for name, value in payload.items() if name not in _RESULT_TIMING_FIELDS}
        payload_sha256 = _digest(self._json(identity, "Job result identity"))
        moment = _moment(now)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sidecar_jobs WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                raise LedgerRefusal("unknown_job", job_id)
            if row["claimed_by"] is None:
                raise LedgerRefusal("foreign_device", "no sidecar holds this claim")
            if row["claimed_by"] != device_id:
                raise LedgerRefusal("foreign_device", "result device does not own the claim")
            if row["claim_id"] != claim_id:
                raise LedgerRefusal("identity_mismatch", "claim id does not match the recorded claim")
            if require_artifact_bytes:
                for artifact in artifacts:
                    custody = db.execute("SELECT * FROM sidecar_artifact_transfers WHERE job_id=? AND path=?",
                                         (job_id, artifact["path"])).fetchone()
                    if (custody is None or not custody["complete"] or custody["device_id"] != device_id
                            or custody["claim_id"] != claim_id or custody["sha256"] != artifact["sha256"]
                            or custody["bytes"] != artifact["bytes"]):
                        raise LedgerRefusal("invalid_value", "artifact byte custody is incomplete or mismatched")
                    self._check_artifact_bytes(custody)
            existing = db.execute("SELECT * FROM sidecar_results WHERE job_id=?", (job_id,)).fetchone()
            if existing is not None:
                if existing["payload_sha256"] != payload_sha256:
                    raise LedgerRefusal("duplicate_conflict",
                                        "result is already recorded with a different payload")
                return dict(existing), True
            db.execute(
                """INSERT INTO sidecar_results(result_id,job_id,device_id,outcome,exit_code,payload_json,
                                               payload_sha256,stdout_sha256,stderr_sha256,recorded_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (result_id, job_id, device_id, outcome, exit_code, payload_json, payload_sha256,
                 stdout_sha256, stderr_sha256, moment),
            )
            db.execute("""UPDATE sidecar_jobs SET state=?,finished_at=?,reconcile_required=0,
                                  execution_uncertain=0,updated_at=? WHERE job_id=?""",
                       (outcome, finished_at, moment, job_id))
            db.execute("UPDATE sidecar_job_claims SET state=?,released_at=? WHERE claim_id=?",
                       (outcome, moment, claim_id))
            for artifact in payload["artifacts"]:
                db.execute(
                    """INSERT INTO sidecar_job_artifacts(job_id,device_id,path,sha256,bytes,status,created_at)
                       VALUES(?,?,?,?,?,?,?)""",
                    (job_id, device_id, artifact["path"], artifact["sha256"].lower(),
                     int(artifact["bytes"]), "stored" if require_artifact_bytes else "recorded", moment),
                )
            self._event(db, job_id, device_id, outcome, "Durable result recorded",
                        {"result_id": result_id, "artifacts": payload["artifacts"]}, moment)
            self._audit(db, ROLE_WORKER, device_id, "record_result", job_id,
                        {"result_id": result_id, "outcome": outcome, "payload_sha256": payload_sha256}, moment)
            return dict(db.execute("SELECT * FROM sidecar_results WHERE job_id=?", (job_id,)).fetchone()), False

    def result(self, job_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM sidecar_results WHERE job_id=?", (job_id,)).fetchone()
            return dict(row) if row is not None else None

    @staticmethod
    def _check_artifact_bytes(row) -> None:
        data = bytes(row["data"])
        if len(data) != row["received"] or (row["complete"] and (
                row["received"] != row["bytes"] or hashlib.sha256(data).hexdigest() != row["sha256"])):
            raise LedgerRefusal("invalid_value", "stored artifact digest or length mismatch")

    @staticmethod
    def _artifact_status(row) -> dict:
        SidecarLedger._check_artifact_bytes(row)
        return {"path": row["path"], "sha256": row["sha256"], "bytes": row["bytes"],
                "offset": row["received"], "complete": bool(row["complete"])}

    def offer_artifact(self, *, job_id: str, device_id: str, claim_id: str,
                       path: str, sha256: str, bytes_count: int) -> dict:
        """Bind a byte stream to its acknowledged job claim, never a filesystem destination."""
        try:
            validate_artifacts([{"path": path, "sha256": sha256, "bytes": bytes_count}])
        except ProtocolError as error:
            raise LedgerRefusal(error.code, error.detail) from error
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            job = self._owned(db, job_id, device_id, claim_id)
            row = db.execute("SELECT * FROM sidecar_artifact_transfers WHERE job_id=? AND path=?",
                             (job_id, path)).fetchone()
            if row is not None:
                if (row["device_id"], row["claim_id"], row["sha256"], row["bytes"]) != (
                        device_id, claim_id, sha256, bytes_count):
                    raise LedgerRefusal("duplicate_conflict", "artifact offer changed its bound metadata")
                return self._artifact_status(row)
            if job["state"] not in {"acknowledged", "running"}:
                raise LedgerRefusal("not_dispatched", "artifact requires an acknowledged unfinished job")
            count, total = db.execute("SELECT COUNT(*),COALESCE(SUM(bytes),0) FROM sidecar_artifact_transfers "
                                      "WHERE job_id=?", (job_id,)).fetchone()
            if count >= MAX_ARTIFACT_ROWS or total + bytes_count > self.max_artifact_bytes:
                raise LedgerRefusal("frame_too_large", "artifact manifest exceeds the configured job byte policy")
            complete = bytes_count == 0
            if complete and sha256 != hashlib.sha256(b"").hexdigest():
                raise LedgerRefusal("invalid_value", "empty artifact digest mismatch")
            moment = _moment(None)
            db.execute("INSERT INTO sidecar_artifact_transfers(job_id,device_id,claim_id,path,sha256,bytes,"
                       "received,data,complete,updated_at) VALUES(?,?,?,?,?,?,0,?,?,?)",
                       (job_id, device_id, claim_id, path, sha256, bytes_count, b"", int(complete), moment))
            if complete:
                self._audit(db, ROLE_WORKER, device_id, "artifact_custody", job_id,
                            {"path": path, "sha256": sha256, "bytes": 0}, moment)
            return self._artifact_status(db.execute("SELECT * FROM sidecar_artifact_transfers "
                                                    "WHERE job_id=? AND path=?", (job_id, path)).fetchone())

    def store_artifact_chunk(self, *, job_id: str, device_id: str, claim_id: str,
                             path: str, offset: int, data: bytes) -> dict:
        """Commit a contiguous bounded chunk, or acknowledge an identical durable replay."""
        if (not isinstance(offset, int) or isinstance(offset, bool) or offset < 0
                or not isinstance(data, bytes) or not 0 < len(data) <= MAX_ARTIFACT_CHUNK_BYTES):
            raise LedgerRefusal("invalid_value", "invalid artifact chunk offset or byte length")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._owned(db, job_id, device_id, claim_id)
            row = db.execute("SELECT * FROM sidecar_artifact_transfers WHERE job_id=? AND path=?",
                             (job_id, path)).fetchone()
            if row is None:
                raise LedgerRefusal("invalid_value", "artifact must be offered before any bytes")
            if row["device_id"] != device_id or row["claim_id"] != claim_id:
                raise LedgerRefusal("foreign_device", "artifact belongs to another claim")
            self._check_artifact_bytes(row)
            stored = bytes(row["data"])
            end = offset + len(data)
            if offset < row["received"]:
                if end <= row["received"] and stored[offset:end] == data:
                    return self._artifact_status(row)
                raise LedgerRefusal("duplicate_conflict", "replayed artifact chunk conflicts with custody")
            if row["complete"] or offset != row["received"] or end > row["bytes"]:
                raise LedgerRefusal("invalid_value", "artifact chunk is not a contiguous bounded append")
            combined = stored + data
            complete = end == row["bytes"]
            if complete and hashlib.sha256(combined).hexdigest() != row["sha256"]:
                raise LedgerRefusal("invalid_value", "artifact digest mismatch; chunk not committed")
            moment = _moment(None)
            db.execute("UPDATE sidecar_artifact_transfers SET data=?,received=?,complete=?,updated_at=? "
                       "WHERE job_id=? AND path=?", (combined, end, int(complete), moment, job_id, path))
            if complete:
                self._audit(db, ROLE_WORKER, device_id, "artifact_custody", job_id,
                            {"path": path, "sha256": row["sha256"], "bytes": end}, moment)
            return self._artifact_status(db.execute("SELECT * FROM sidecar_artifact_transfers "
                                                    "WHERE job_id=? AND path=?", (job_id, path)).fetchone())

    def artifact_bytes(self, job_id: str, path: str) -> bytes:
        with self.connect() as db:
            row = db.execute("SELECT * FROM sidecar_artifact_transfers WHERE job_id=? AND path=?",
                             (job_id, path)).fetchone()
            if row is None or not row["complete"]:
                raise LedgerRefusal("invalid_value", "artifact byte custody is incomplete")
            self._check_artifact_bytes(row)
            return bytes(row["data"])

    def cancel(self, *, operator_id: str, job_id: str, reason: str, now: float | None = None) -> dict:
        moment = _moment(now)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sidecar_jobs WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                raise KeyError("Unknown sidecar job")
            if row["state"] in TERMINAL_STATES:
                # The cancellation is audited even when it changes nothing: an operator action
                # against a finished job is still a recorded management effect, not a silent no-op.
                self._audit(db, ROLE_OPERATOR, operator_id, "cancel_job", job_id,
                            {"reason": reason, "already_terminal": row["state"]}, moment)
                return self._job(db, job_id)
            db.execute("UPDATE sidecar_jobs SET state='cancelled',finished_at=?,updated_at=? WHERE job_id=?",
                       (moment, moment, job_id))
            if row["claim_id"]:
                db.execute("UPDATE sidecar_job_claims SET state='cancelled',released_at=? WHERE claim_id=?",
                           (moment, row["claim_id"]))
            self._event(db, job_id, row["claimed_by"], "cancelled", reason, {"reason": reason}, moment)
            self._audit(db, ROLE_OPERATOR, operator_id, "cancel_job", job_id, {"reason": reason}, moment)
            return self._job(db, job_id)

    def expire_claims(self, *, now: float | None = None) -> list[dict]:
        """Release expired claims that were never acknowledged; acknowledged work is never replayed."""
        moment = _moment(now)
        released = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT * FROM sidecar_jobs WHERE state='claimed'
                                 AND claim_expires_at IS NOT NULL AND claim_expires_at<=?""",
                              (moment,)).fetchall()
            for row in rows:
                db.execute("""UPDATE sidecar_jobs SET state='dispatched',claimed_by=NULL,claim_id=NULL,
                                      claim_expires_at=NULL,updated_at=? WHERE job_id=?""",
                           (moment, row["job_id"]))
                db.execute("UPDATE sidecar_job_claims SET state='expired',released_at=? WHERE claim_id=?",
                           (moment, row["claim_id"]))
                self._event(db, row["job_id"], row["claimed_by"], "released",
                            "Claim lease expired before acknowledgment; no execution was acknowledged",
                            {"previous_claim_id": row["claim_id"]}, moment)
                released.append({"job_id": row["job_id"], "previous_claim_id": row["claim_id"]})
        return released

    # ----------------------------------------------------------------- reconciliation
    def reconcile(self, *, device_id: str, pending: list[dict], now: float | None = None) -> list[dict]:
        """Per owned job: resend a durable outcome, confirm recorded, or hold uncertain. Never rerun."""
        moment = _moment(now)
        directives = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for item in pending:
                job_id, claim_id, state = item["job_id"], item["claim_id"], item["state"]
                row = db.execute("SELECT * FROM sidecar_jobs WHERE job_id=?", (job_id,)).fetchone()
                if row is None:
                    directives.append({"job_id": job_id, "action": "uncertain_hold"})
                    continue
                prior_claim = db.execute("SELECT 1 FROM sidecar_job_claims WHERE job_id=? AND claim_id=? "
                                         "AND device_id=?", (job_id, claim_id, device_id)).fetchone()
                recovering_expired_result = (state == "result_pending" and row["claimed_by"] is None
                                             and row["claim_id"] is None and prior_claim is not None)
                if row["claimed_by"] != device_id and not recovering_expired_result:
                    directives.append({"job_id": job_id, "action": "uncertain_hold"})
                    self._event(db, job_id, device_id, "partial",
                                "Reported work belongs to another sidecar identity",
                                {"claim_id": claim_id, "holder": row["claimed_by"]}, moment)
                    continue
                if row["claim_id"] != claim_id and not recovering_expired_result:
                    directives.append({"job_id": job_id, "action": "uncertain_hold"})
                    self._event(db, job_id, device_id, "partial", "Claim identity mismatch during reconciliation",
                                {"reported_claim_id": claim_id}, moment)
                    continue
                result = db.execute("SELECT result_id FROM sidecar_results WHERE job_id=?", (job_id,)).fetchone()
                if result is not None:
                    action = "already_recorded" if result["result_id"] == item.get("result_id") else "uncertain_hold"
                    directives.append({"job_id": job_id, "action": action})
                    if action == "uncertain_hold":
                        self._event(db, job_id, device_id, "partial", "Durable result identity mismatch",
                                    {"reported_result_id": item.get("result_id")}, moment)
                    continue
                if state == "result_pending":
                    db.execute("""UPDATE sidecar_jobs SET state='acknowledged',claimed_by=?,claim_id=?,
                                          ack_persisted_at=COALESCE(ack_persisted_at,?),updated_at=?
                                  WHERE job_id=?""", (device_id, claim_id, moment, moment, job_id))
                    directives.append({"job_id": job_id, "action": "resend_result"})
                    self._event(db, job_id, device_id, "reconciled", "Durable outcome will be resent",
                                {"claim_id": claim_id, "agent_state": state}, moment)
                    continue
                db.execute("""UPDATE sidecar_jobs SET state='uncertain',execution_uncertain=1,
                                      reconcile_required=1,claimed_by=?,claim_id=?,updated_at=?
                              WHERE job_id=?""", (device_id, claim_id, moment, job_id))
                db.execute("UPDATE sidecar_job_claims SET state='uncertain' WHERE claim_id=?", (claim_id,))
                directives.append({"job_id": job_id, "action": "uncertain_hold"})
                self._event(db, job_id, device_id, "partial",
                            "Execution was interrupted; outcome is uncertain and will not be replayed",
                            {"claim_id": claim_id, "agent_state": state}, moment)
            self._audit(db, ROLE_WORKER, device_id, "reconcile", None,
                        {"pending": pending, "directives": directives}, moment)
        return directives

    def recover(self, *, now: float | None = None) -> dict:
        """Controller restart: release un-ACKed expired claims, hold started work uncertain."""
        moment = _moment(now)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            uncertain = db.execute(
                "SELECT job_id,claimed_by,claim_id FROM sidecar_jobs WHERE state IN ('acknowledged','running')"
            ).fetchall()
            for row in uncertain:
                db.execute("""UPDATE sidecar_jobs SET state='uncertain',execution_uncertain=1,
                                      reconcile_required=1,updated_at=? WHERE job_id=?""",
                           (moment, row["job_id"]))
                if row["claim_id"]:
                    db.execute("UPDATE sidecar_job_claims SET state='uncertain' WHERE claim_id=?",
                               (row["claim_id"],))
                self._event(db, row["job_id"], row["claimed_by"], "partial",
                            "Controller restart: acknowledged execution is uncertain and is not replayed",
                            {"error_code": "PROCESS_RESTART_DURING_EXECUTION", "verification": "UNCERTAIN"}, moment)
            released = db.execute("""SELECT job_id,claim_id FROM sidecar_jobs WHERE state='claimed'
                                     AND claim_expires_at IS NOT NULL AND claim_expires_at<=?""",
                                  (moment,)).fetchall()
            for row in released:
                db.execute("""UPDATE sidecar_jobs SET state='dispatched',claimed_by=NULL,claim_id=NULL,
                                      claim_expires_at=NULL,updated_at=? WHERE job_id=?""",
                           (moment, row["job_id"]))
                db.execute("UPDATE sidecar_job_claims SET state='expired',released_at=? WHERE claim_id=?",
                           (moment, row["claim_id"]))
                self._event(db, row["job_id"], None, "released",
                            "Claim lease expired with no acknowledgment",
                            {"previous_claim_id": row["claim_id"]}, moment)
            self._audit(db, ROLE_CONTROLLER, "controller", "recover", None,
                        {"uncertain": [row["job_id"] for row in uncertain],
                         "released": [row["job_id"] for row in released]}, moment)
        return {"uncertain": [row["job_id"] for row in uncertain],
                "released": [row["job_id"] for row in released]}

    # ------------------------------------------------------------------------ queries
    def events(self, job_id: str) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM sidecar_job_events WHERE job_id=? ORDER BY id", (job_id,))
            return [self._decoded(row, "details_json", "details") for row in rows]

    def artifacts(self, job_id: str) -> list[dict]:
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM sidecar_job_artifacts WHERE job_id=? ORDER BY id", (job_id,))]

    def claims(self, job_id: str) -> list[dict]:
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM sidecar_job_claims WHERE job_id=? ORDER BY granted_at", (job_id,))]

    def audit(self, *, operation: str | None = None, actor_role: str | None = None,
              target_id: str | None = None) -> list[dict]:
        clauses, values = [], []
        for column, value in (("operation", operation), ("actor_role", actor_role), ("target_id", target_id)):
            if value:
                clauses.append(f"{column}=?")
                values.append(value)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as db:
            rows = db.execute(f"SELECT * FROM sidecar_audit{where} ORDER BY id", values)
            return [self._decoded(row, "details_json", "details") for row in rows]

    def token_state(self, token: str) -> dict | None:
        """Reads back enrollment token bookkeeping; the token itself is never stored."""
        with self.connect() as db:
            row = db.execute("SELECT * FROM sidecar_enrollment_tokens WHERE token_sha256=?",
                             (_digest(token),)).fetchone()
            if row is None:
                return None
            result = dict(row)
            result.pop("token_sha256")
            return result


class AgentStateStore:
    """Per-sidecar protected state: identity, owned claims and durable outcomes.

    Pointing this at volatile storage is legitimate for a diskless sidecar: the
    identity is then reported as not persisted and enrollment happens again after
    a cold reboot instead of a invented hardware identity being claimed.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(_AGENT_SCHEMA)

    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def identity(self) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM agent_identity WHERE id=1").fetchone()
            return dict(row) if row is not None else None

    def adopt_identity(self, *, device_id: str, state_persisted: bool) -> dict:
        """Refuse to swap in another sidecar's identity."""
        if not is_id(device_id):
            raise LedgerRefusal("identity_mismatch", "device id must be a stable UUID")
        with self.connect() as db:
            row = db.execute("SELECT * FROM agent_identity WHERE id=1").fetchone()
            if row is not None:
                if row["device_id"] != device_id:
                    raise LedgerRefusal("identity_mismatch", f"protected state belongs to {row['device_id']}")
                db.execute("UPDATE agent_identity SET state_persisted=?,updated_at=? WHERE id=1",
                           (1 if state_persisted else 0, time.time()))
                return dict(db.execute("SELECT * FROM agent_identity WHERE id=1").fetchone())
            db.execute("INSERT INTO agent_identity(id,device_id,state_persisted,created_at,updated_at) "
                       "VALUES(1,?,?,?,?)", (device_id, 1 if state_persisted else 0, time.time(), time.time()))
            return dict(db.execute("SELECT * FROM agent_identity WHERE id=1").fetchone())

    def record_ack(self, *, job_id: str, claim_id: str, argv_sha256: str, result_id: str,
                   template_id: str, work_dir: str, deadline_at: float) -> dict:
        """Persisted before the subprocess starts so a restart can never lose the intent."""
        if DIGEST.fullmatch(argv_sha256 or "") is None:
            raise LedgerRefusal("invalid_value", "argv digest must be sha256 hex")
        if not is_id(result_id):
            raise LedgerRefusal("identity_mismatch", "result id must be a stable UUID")
        with self.connect() as db:
            row = db.execute("SELECT * FROM agent_owned_jobs WHERE job_id=?", (job_id,)).fetchone()
            if row is not None:
                if row["claim_id"] != claim_id:
                    raise LedgerRefusal("foreign_device", "job is owned under a different claim")
                if row["argv_sha256"] != argv_sha256:
                    raise LedgerRefusal("duplicate_conflict",
                                        "job was acknowledged with a different argv digest")
                return {**dict(row), "duplicated": True}
            db.execute(
                """INSERT INTO agent_owned_jobs(job_id,claim_id,argv_sha256,result_id,template_id,work_dir,
                                                state,ack_persisted_at,deadline_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                (job_id, claim_id, argv_sha256, result_id, template_id, str(Path(work_dir)),
                 "acked", time.time(), deadline_at),
            )
            return {**dict(db.execute("SELECT * FROM agent_owned_jobs WHERE job_id=?", (job_id,)).fetchone()),
                    "duplicated": False}

    def mark_executing(self, *, job_id: str, claim_id: str, pid: int | None = None) -> dict:
        with self.connect() as db:
            cursor = db.execute(
                """UPDATE agent_owned_jobs SET state='executing',started_at=?,pid=?
                   WHERE job_id=? AND claim_id=? AND state IN ('acked','uncertain')""",
                (time.time(), pid, job_id, claim_id),
            )
            if cursor.rowcount != 1:
                raise LedgerRefusal("foreign_device", "no acknowledged claim to start")
            return dict(db.execute("SELECT * FROM agent_owned_jobs WHERE job_id=?", (job_id,)).fetchone())

    def record_outcome(self, *, job_id: str, claim_id: str, outcome: str, exit_code: int | None,
                       stdout_sha256: str, stderr_sha256: str, artifacts: list[dict]) -> dict:
        payload = {"outcome": outcome, "exit_code": exit_code, "stdout_sha256": stdout_sha256,
                   "stderr_sha256": stderr_sha256, "artifacts": sorted(artifacts, key=lambda item: item["path"]),
                   "finished_at": time.time()}
        payload_json = canonical_json(payload)
        with self.connect() as db:
            cursor = db.execute(
                """UPDATE agent_owned_jobs SET state='result_pending',payload_json=?,payload_sha256=?,
                                              finished_at=?
                   WHERE job_id=? AND claim_id=? AND state IN ('acked','executing','uncertain','result_pending')""",
                (payload_json, hashlib.sha256(payload_json.encode("utf-8")).hexdigest(), time.time(),
                 job_id, claim_id),
            )
            if cursor.rowcount != 1:
                raise LedgerRefusal("foreign_device", "no owned claim holds this job")
            return dict(db.execute("SELECT * FROM agent_owned_jobs WHERE job_id=?", (job_id,)).fetchone())

    def outcome(self, job_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM agent_owned_jobs WHERE job_id=?", (job_id,)).fetchone()
            if row is None or not row["payload_json"]:
                return None
            result = dict(row)
            result["payload"] = json.loads(result.pop("payload_json"))
            return result

    def mark_delivered(self, job_id: str) -> dict:
        with self.connect() as db:
            cursor = db.execute("UPDATE agent_owned_jobs SET state='delivered',delivered_at=? WHERE job_id=?",
                                (time.time(), job_id))
            if cursor.rowcount != 1:
                raise LedgerRefusal("unknown_job", job_id)
            return dict(db.execute("SELECT * FROM agent_owned_jobs WHERE job_id=?", (job_id,)).fetchone())

    def forget(self, job_id: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM agent_owned_jobs WHERE job_id=?", (job_id,))

    def outstanding(self) -> list[dict]:
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                """SELECT * FROM agent_owned_jobs
                   WHERE state IN ('acked','executing','result_pending','uncertain')
                   ORDER BY ack_persisted_at""")]

    def reconcile_pending(self) -> list[dict]:
        """What the agent reports after a restart: owned, unresolved work only."""
        with self.connect() as db:
            rows = db.execute(
                """SELECT job_id,claim_id,result_id,state FROM agent_owned_jobs
                   WHERE state IN ('acked','executing','result_pending') ORDER BY ack_persisted_at""").fetchall()
            pending = []
            for row in rows:
                if row["state"] in {"acked", "executing"}:
                    db.execute("UPDATE agent_owned_jobs SET state='uncertain' WHERE job_id=?", (row["job_id"],))
                pending.append({"job_id": row["job_id"], "claim_id": row["claim_id"],
                                "result_id": row["result_id"],
                                "state": "result_pending" if row["state"] == "result_pending"
                                else ("executing" if row["state"] == "executing" else "acked")})
            return pending

    def interrupted(self) -> list[dict]:
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM agent_owned_jobs WHERE state='uncertain' ORDER BY ack_persisted_at")]

    def has_run(self, job_id: str) -> bool:
        """True once acknowledgment was persisted, so a restart never re-dispatches."""
        with self.connect() as db:
            row = db.execute("SELECT ack_persisted_at FROM agent_owned_jobs WHERE job_id=?", (job_id,)).fetchone()
            return row is not None and row["ack_persisted_at"] is not None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS sidecar_devices (
    device_id TEXT PRIMARY KEY,
    device_class TEXT NOT NULL CHECK(device_class IN ('persistent','diskless')),
    state_persisted INTEGER NOT NULL CHECK(state_persisted IN (0,1)),
    status TEXT NOT NULL CHECK(status IN ('registered','enrolled','revoked')),
    enrolled_at REAL,
    last_seen_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL);

CREATE TABLE IF NOT EXISTS sidecar_credentials (
    fingerprint TEXT PRIMARY KEY,
    device_id TEXT REFERENCES sidecar_devices(device_id),
    identity_uri TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('worker','operator','controller')),
    issued_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('active','revoked','expired','rotated')),
    generation INTEGER NOT NULL,
    issued_by_operator TEXT NOT NULL,
    revoked_at REAL);
CREATE UNIQUE INDEX IF NOT EXISTS sidecar_credentials_active_per_subject
    ON sidecar_credentials(identity_uri) WHERE status='active';

CREATE TABLE IF NOT EXISTS sidecar_enrollment_tokens (
    token_id TEXT PRIMARY KEY,
    device_id TEXT NOT NULL REFERENCES sidecar_devices(device_id),
    token_sha256 TEXT NOT NULL UNIQUE,
    issued_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    consumed_at REAL,
    consumed_by_fingerprint TEXT,
    issued_by_operator TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS sidecar_device_metrics (
    device_id TEXT PRIMARY KEY REFERENCES sidecar_devices(device_id),
    metrics_json TEXT NOT NULL,
    metrics_sha256 TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    collected_at REAL NOT NULL);

CREATE TABLE IF NOT EXISTS sidecar_runtime_inventory (
    device_id TEXT PRIMARY KEY REFERENCES sidecar_devices(device_id),
    session_id TEXT NOT NULL,
    sequence INTEGER NOT NULL CHECK(sequence >= 0),
    report_json TEXT NOT NULL,
    report_sha256 TEXT NOT NULL,
    collected_at REAL NOT NULL);

CREATE TABLE IF NOT EXISTS sidecar_jobs (
    job_id TEXT PRIMARY KEY,
    request_key TEXT NOT NULL UNIQUE,
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    template_id TEXT NOT NULL,
    params_json TEXT NOT NULL,
    params_sha256 TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('dispatched','claimed','acknowledged','running','completed',
                                        'failed','cancelled','deadline_exceeded','refused','uncertain')),
    target_device_id TEXT,
    claimed_by TEXT,
    claim_id TEXT,
    claim_expires_at REAL,
    ack_persisted_at REAL,
    argv_sha256 TEXT,
    started_at REAL,
    finished_at REAL,
    deadline_at REAL NOT NULL,
    execution_uncertain INTEGER NOT NULL DEFAULT 0,
    reconcile_required INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS sidecar_jobs_state ON sidecar_jobs(state,created_at);

CREATE TABLE IF NOT EXISTS sidecar_job_claims (
    claim_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES sidecar_jobs(job_id),
    device_id TEXT NOT NULL,
    granted_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    acked_at REAL,
    released_at REAL,
    state TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS sidecar_job_claims_job ON sidecar_job_claims(job_id,granted_at);

CREATE TABLE IF NOT EXISTS sidecar_job_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES sidecar_jobs(job_id),
    device_id TEXT,
    phase TEXT NOT NULL,
    message TEXT NOT NULL,
    details_json TEXT NOT NULL,
    details_sha256 TEXT NOT NULL,
    created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS sidecar_job_events_job ON sidecar_job_events(job_id,id);

CREATE TABLE IF NOT EXISTS sidecar_job_artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES sidecar_jobs(job_id),
    device_id TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS sidecar_job_artifacts_job ON sidecar_job_artifacts(job_id,id);

CREATE TABLE IF NOT EXISTS sidecar_artifact_transfers (
    job_id TEXT NOT NULL REFERENCES sidecar_jobs(job_id),
    device_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    bytes INTEGER NOT NULL CHECK(bytes >= 0),
    received INTEGER NOT NULL CHECK(received >= 0 AND received <= bytes),
    data BLOB NOT NULL,
    complete INTEGER NOT NULL CHECK(complete IN (0,1)),
    updated_at REAL NOT NULL,
    PRIMARY KEY(job_id,path));

CREATE TABLE IF NOT EXISTS sidecar_results (
    result_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL UNIQUE REFERENCES sidecar_jobs(job_id),
    device_id TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('completed','failed','cancelled','deadline_exceeded','refused')),
    exit_code INTEGER,
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    stdout_sha256 TEXT NOT NULL,
    stderr_sha256 TEXT NOT NULL,
    recorded_at REAL NOT NULL);

CREATE TABLE IF NOT EXISTS sidecar_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_role TEXT NOT NULL CHECK(actor_role IN ('operator','worker','controller')),
    actor_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    target_id TEXT,
    details_json TEXT NOT NULL,
    details_sha256 TEXT NOT NULL,
    created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS sidecar_audit_operation ON sidecar_audit(operation,id);
"""

_AGENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_identity (
    id INTEGER PRIMARY KEY CHECK(id=1),
    device_id TEXT NOT NULL,
    state_persisted INTEGER NOT NULL CHECK(state_persisted IN (0,1)),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL);

CREATE TABLE IF NOT EXISTS agent_owned_jobs (
    job_id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL UNIQUE,
    argv_sha256 TEXT NOT NULL,
    result_id TEXT NOT NULL,
    template_id TEXT NOT NULL,
    work_dir TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('acked','executing','uncertain','result_pending','delivered')),
    payload_json TEXT,
    payload_sha256 TEXT,
    ack_persisted_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    delivered_at REAL,
    pid INTEGER,
    deadline_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS agent_owned_jobs_state ON agent_owned_jobs(state,ack_persisted_at);
"""
