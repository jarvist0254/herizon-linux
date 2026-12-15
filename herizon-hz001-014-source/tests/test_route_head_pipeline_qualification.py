import hashlib
import json
from pathlib import Path

import pytest

from scripts.qualify_os_controller_route_head import load_suite, score_case
from li.os_controller import ROUTES


def _sample_rows():
    return [dict(case_id=f"case-{route}", route=route,
                query=("read allowed.txt" if route == "intent" else
                       "extract Email from source" if route == "autofill" else f"example {route} request"),
                expected_query=("read allowed.txt" if route == "intent" else
                       "extract Email from source" if route == "autofill" else f"example {route} request"),
                fields=(["Email"] if route == "autofill" else [])) for route in sorted(ROUTES)]


def _write_suite(tmp_path, rows):
    path = tmp_path / "suite.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return path, digest


def test_external_suite_requires_explicit_hash_count_and_balanced_routes(tmp_path):
    path, digest = _write_suite(tmp_path, _sample_rows())
    actual, cases = load_suite(path, expected_sha256=digest, expected_count=7)
    assert actual == digest
    assert len(cases) == 7
    with pytest.raises(ValueError, match="SHA-256"):
        load_suite(path, expected_sha256="0" * 64, expected_count=7)
    with pytest.raises(ValueError, match="case count"):
        load_suite(path, expected_sha256=digest, expected_count=70)


def test_external_suite_rejects_duplicate_ids_or_unbalanced_route_counts(tmp_path):
    rows = _sample_rows()
    rows[-1]["case_id"] = rows[0]["case_id"]
    path, digest = _write_suite(tmp_path, rows)
    with pytest.raises(ValueError, match="identifiers"):
        load_suite(path, expected_sha256=digest, expected_count=7)
    rows = _sample_rows()
    rows[0]["route"] = "documents"
    rows[0]["fields"] = []
    path, digest = _write_suite(tmp_path, rows)
    with pytest.raises(ValueError, match="balanced"):
        load_suite(path, expected_sha256=digest, expected_count=7)


def test_external_suite_requires_closed_case_schema_and_explicit_fields(tmp_path):
    rows = _sample_rows()
    rows[0]["unexpected"] = "extra gold key"
    path, digest = _write_suite(tmp_path, rows)
    with pytest.raises(ValueError, match="exactly"):
        load_suite(path, expected_sha256=digest, expected_count=7)
    rows = _sample_rows()
    next(row for row in rows if row["route"] == "autofill")["fields"] = []
    path, digest = _write_suite(tmp_path, rows)
    with pytest.raises(ValueError, match="explicit fields"):
        load_suite(path, expected_sha256=digest, expected_count=7)


def test_wrapped_proposal_rejects_mutation_even_if_head_suggests_safe_route():
    from scripts.qualify_os_controller_route_head import Case
    case = Case("mut", "refuse", "Delete the local backups.", "Delete the local backups.", ())
    hints = {"os_route": {"label": "system", "decision": "CANDIDATE", "input_truncated": False}}
    result = score_case(case, None, hints)
    assert result["proposal"]["route"] == "refuse"
    assert result["refusal_correct"]
    assert not result["admitted"]

