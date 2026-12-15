"""HZ-063 Plain-English Error Intelligence -- ``li/errors/`` contract tests.

Every invariant has a *discriminating negative control*: the single field that must break
the check is perturbed, the raise is asserted, and the unperturbed construction is
asserted to pass in the same test.  A test that only ever sees the happy path cannot tell
an enforced invariant from an unused argument, so both halves are required here.

Offline and deterministic: no network, no model, no GPU, no ``state/``, ``workspaces/``,
``logs/`` or ``results/`` -- every write goes to pytest's ``tmp_path``.
"""
from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

import pytest

from li.hz.availability import AVAILABILITY_STATES, AvailabilityState, CapabilityFault
from li.hz.envelope import CONFIDENCE_BANDS, ConfidenceBand, EvidenceRef, EvidenceSource

from li.errors import codes as codes_mod
from li.errors import collector as collector_mod
from li.errors import explain as explain_mod
from li.errors import redaction as redaction_mod
from li.errors.codes import (
    ABSTENTION_RULE_ID,
    CODE_TO_AVAILABILITY,
    CODE_VALUES,
    EFFECT_CLAIMS,
    ERROR_CODES,
    HZ_UNCLASSIFIED,
    PROVENANCE_VOCABULARY,
    RECOVERY_CODES,
    REPAIRABILITY_VOCABULARY,
    Classification,
    CodeDefinition,
    EvidenceItem,
    Rule,
    classify,
    make_evidence,
    safe_template_token,
)
from li.errors.collector import (
    STORED_RAW_MAX_CHARS,
    CollectorError,
    CorrelationRecord,
    DuplicateOccurrenceError,
    ErrorOccurrenceLog,
    LogIntegrityError,
    OccurrenceDraft,
    OccurrenceRecord,
    raw_ref_for,
)
from li.errors.explain import (
    ERROR_SCHEMA_VERSION,
    MACHINE_FIELDS,
    PUBLIC_FIELDS,
    Explanation,
    ExplanationInvariantError,
    explain,
)
from li.errors.redaction import (
    REDACTION_PLACEHOLDER,
    RULE_NAMES,
    RedactedText,
    RedactionError,
    RedactionPolicy,
    redact_text,
    redact_value,
)

FROZEN = "2026-09-24T00:00:00+00:00"

#: Seeded secrets.  Every one of these must be absent from every stored copy and from
#: every public and machine field of an explanation, as a substring.
SEEDED_SECRETS = (
    "sk-proj-ZXljk39dGhpcyBpc2FuYXRlY3JlZHi0NTY3ODkw",
    "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
    "hunter2needle",
    "thomas.kowalski@jehorizon.com",
    "BtX9qLm4Zr7YwE1sKdNfPgHj",
    "s3cr3tpw",
    "C:\\Users\\thomas\\Documents\\project",
    "thomas",
)

RAWMIX = (
    "Authorization: Bearer {tok} failed for {user} reading {path}: "
    "password='{pw}' client_secret=\"{cs}\" postgres://liu:{dbpw}@db.internal:5432/prod"
).format(
    tok=SEEDED_SECRETS[4],
    user=SEEDED_SECRETS[3],
    path=SEEDED_SECRETS[6] + "\\notes.txt",
    pw=SEEDED_SECRETS[2],
    cs=SEEDED_SECRETS[1],
    dbpw=SEEDED_SECRETS[5],
)


def evidence(kind: str = "status_code", value: str = "HZ_TARGET_NOT_FOUND") -> EvidenceItem:
    return make_evidence(kind, value, ref="evidence/error/signal", observed_at=FROZEN)


def build(**overrides):
    """A known-good explanation; perturb exactly one field with ``overrides``."""
    kwargs = {
        "occurrence_id": "err-invariant-1",
        "error_code": "HZ_PERMISSION_DENIED",
        "provenance": "confirmed",
        "confidence": ConfidenceBand.CONFIRMED_BY_EVIDENCE,
        "confirmed_evidence": (evidence("status_code", "PERMISSION_DENIED"),),
        "next_actions": ("authority.grant", "errors.expand_raw"),
        "raw_detail_ref": "evidence/error/raw/err-invariant-1",
        "allowed_recovery_codes": frozenset(
            {"authority.grant", "errors.expand_raw", "operator.review"}
        ),
    }
    kwargs.update(overrides)
    return Explanation(**kwargs)


def make_log(tmp_path: Path) -> ErrorOccurrenceLog:
    return ErrorOccurrenceLog(tmp_path, policy=RedactionPolicy(name="test-log"))


def store_one(tmp_path: Path, *, raw: str = RAWMIX, **overrides) -> OccurrenceRecord:
    kwargs = {
        "component": "files.open",
        "operation": "read",
        "target_ref": SEEDED_SECRETS[6] + "\\notes.txt",
        "raw_detail": raw,
        "exit_code": 13,
        "status_code": "PERMISSION_DENIED",
        "task_id": "task-0001",
        "observation_refs": ("evidence/window-identity",),
        "signals": {"errno": 13},
        "occurrence_id": "err-stored-1",
        "recorded_at": FROZEN,
    }
    kwargs.update(overrides)
    return make_log(tmp_path).append(OccurrenceDraft(**kwargs).to_record())


# ------------------------------------------------------------------ 1. the registry


REQUIRED_CODES = (
    "HZ_STORAGE_SPACE_INSUFFICIENT",
    "HZ_PERMISSION_DENIED",
    "HZ_TARGET_AMBIGUOUS",
    "HZ_TARGET_NOT_FOUND",
    "HZ_CAPABILITY_UNAVAILABLE",
    "HZ_CAPABILITY_DISABLED",
    "HZ_ADAPTER_INTERRUPTED",
    "HZ_RESOURCE_CONTENTION",
    "HZ_INDEX_STALE",
    "HZ_LANE_UNAVAILABLE",
    "HZ_AUTHORITY_EXPIRED",
    "HZ_COMMAND_UNKNOWN",
    "HZ_AUDIO_UNAVAILABLE",
    "HZ_DISPLAY_UNAVAILABLE",
    "HZ_VERIFIER_TIMEOUT",
    "HZ_DEVICE_ABSENT",
    "HZ_UNCLASSIFIED",
)


def test_registry_contains_every_required_code_and_nothing_outside_the_shape():
    assert set(REQUIRED_CODES) <= set(CODE_VALUES)
    assert all(code.startswith("HZ_") for code in CODE_VALUES)
    # negative control: a code outside the closed registry is not accepted as a key, and
    # the registry itself refuses to be widened by a caller.
    assert "HZ_TOTALLY_INVENTED" not in CODE_VALUES
    with pytest.raises(Exception):
        Explanation(
            occurrence_id="err-x",
            error_code="HZ_TOTALLY_INVENTED",
            provenance="hypothesis",
        )
    # unperturbed: every required code is present and renderable
    for code in REQUIRED_CODES:
        assert ERROR_CODES[code].code == code


def test_every_code_names_the_copy_fields_and_one_availability_state():
    for code, definition in ERROR_CODES.items():
        assert definition.title and definition.impact and definition.what_happened_template
        assert definition.repairability in REPAIRABILITY_VOCABULARY, code
        assert definition.effect in EFFECT_CLAIMS, code
        assert isinstance(definition.availability, AvailabilityState), code
        assert definition.default_recovery_codes <= RECOVERY_CODES, code
    # the projection table is data, and it covers exactly the registry
    assert set(CODE_TO_AVAILABILITY) == set(CODE_VALUES)
    assert set(CODE_TO_AVAILABILITY.values()) <= set(AVAILABILITY_STATES)
    # negative control: the mapping is not a free attribute -- an out-of-ladder state
    # cannot be attached to an entry.
    with pytest.raises(codes_mod.ErrorCodeRegistryError):
        dataclasses.replace(ERROR_CODES["HZ_PERMISSION_DENIED"], availability="KINDA")
    # unperturbed
    assert dataclasses.replace(
        ERROR_CODES["HZ_PERMISSION_DENIED"], availability=AvailabilityState.DEGRADED
    ).availability is AvailabilityState.DEGRADED


def test_no_effect_claim_in_the_registry_can_assert_a_completed_change():
    # The closed effect vocabulary has no "the work finished" token, so no entry can
    # claim success.  Negative control is that the vocabulary is *closed*.
    assert EFFECT_CLAIMS == frozenset(
        {"nothing_changed", "nothing_attempted", "possibly_changed", "unknown"}
    )
    with pytest.raises(codes_mod.ErrorCodeRegistryError):
        dataclasses.replace(ERROR_CODES["HZ_INDEX_STALE"], effect="completed_and_shipped")
    for definition in ERROR_CODES.values():
        rendered = definition.render_impact()
        assert definition.effect in EFFECT_CLAIMS
        assert "completed successfully" not in rendered


def test_registry_refuses_a_recovery_code_outside_the_closed_set():
    base = ERROR_CODES["HZ_TARGET_NOT_FOUND"]
    # negative control
    with pytest.raises(codes_mod.ErrorCodeRegistryError):
        dataclasses.replace(base, default_recovery_codes=frozenset({"rm.rf_root"}))
    # unperturbed
    assert dataclasses.replace(
        base, default_recovery_codes=frozenset({"index.refresh"})
    ).default_recovery_codes == frozenset({"index.refresh"})


def test_only_the_abstention_code_may_be_marked_as_an_abstention():
    # negative control
    with pytest.raises(codes_mod.ErrorCodeRegistryError):
        dataclasses.replace(ERROR_CODES["HZ_DEVICE_ABSENT"], abstention=True)
    # unperturbed
    assert ERROR_CODES[HZ_UNCLASSIFIED].abstention is True
    assert ERROR_CODES[HZ_UNCLASSIFIED].default_confidence is (
        ConfidenceBand.INSUFFICIENT_EVIDENCE
    )


# -------------------------------------------------------------- 2. the total classifier


def adversarial_junk_inputs() -> list:
    """50+ inputs that carry no classifiable signal, built here rather than hard-coded."""

    class Explodes:
        """Attribute access raises: totality must survive a hostile object."""

        def __getattr__(self, name):
            raise RuntimeError(f"refusing to hand out {name}")

        def __str__(self):
            raise RuntimeError("unprintable")

        def __repr__(self):
            raise RuntimeError("unrepr-able")

    junk: list = [
        None,
        True,
        False,
        0,
        -1,
        1.5,
        float("nan"),
        float("inf"),
        "",
        " ",
        "\x00\x1f",
        "no space left on device",
        {"no_space_left_on_device": True},
        {"errno": "not-a-number"},
        {"errno": None},
        {"errno": []},
        {"status_code": ""},
        {"status_code": None},
        {"status_code": 12.5},
        {"availability": "AVAILABLE"},
        {"availability": "DEGRADED"},
        {"availability": "kinda_available"},
        {"component": "verifier"},
        {"operation": "exec"},
        {"candidates": 1},
        {"candidates": "two"},
        {"exit_code": 0},
        {"exit_code": "abc"},
        {"signals": "not-a-mapping"},
        {"signals": {"unknown_key": "unknown_value"}},
        [],
        {},
        (),
        set(),
        frozenset(),
        [1, 2, 3],
        {"a": object()},
        object(),
        lambda: None,
        Ellipsis,
        bytearray(b"\x00\xff"),
        b"bytes",
        complex(1, 2),
        {"weird.key": "value", ("tuple", "key"): 1},
        {1: "int key"},
        Exception("raised"),
        KeyboardInterrupt("signal"),
        re.compile(r"(?i)no space left"),
        dataclasses.fields(OccurrenceRecord),
        Path("C:/Users/thomas"),
        {"raw_excerpt": None},
        {"raw_excerpt": 42},
        {"raw_excerpt": "a sentence about feelings"},
        {"raw_excerpt": "\u00e9\u00e8\u00fc unicode noise"},
        {"errno": 2**70},
        {"exit_code": 10**9},
        {"status_code": "x" * 5000},
        {"command": "C:\\Windows\\System32\\cmd.exe"},
        {"budget": float("nan")},
        {"candidates": {"a": 1}},
        Explodes(),
        {"self": Explodes()},
    ]
    for size in (3, 5, 7):
        junk.append({f"key_{i}": i for i in range(size)})
        junk.append([{"nested": {i}} for i in range(size)])
    return junk


def test_classifier_is_total_over_adversarial_input(no_network):
    junk = adversarial_junk_inputs()
    assert len(junk) >= 50, "the adversarial set must stay broad"
    for entry in junk:
        result = classify(entry)
        assert isinstance(result, Classification)
        # negative control for totality: no guess, no exception, no fabricated evidence
        assert result.code == HZ_UNCLASSIFIED, entry
        assert result.confidence is ConfidenceBand.INSUFFICIENT_EVIDENCE
        assert result.abstained is True
        assert result.evidence == ()
        assert result.rule_id == ABSTENTION_RULE_ID
        assert result.abstention_reason in codes_mod.ABSTENTION_REASONS
        # and the copy built on top of an abstention stays honest
        copy = explain(result, occurrence_id="err-junk", raw_detail_ref="evidence/error/raw")
        assert copy.likely_cause is None
        assert copy.provenance == "hypothesis"
        assert copy.confidence is ConfidenceBand.INSUFFICIENT_EVIDENCE
        assert copy.to_public_dict()["confirmed_evidence"] == []


def test_an_unrecognised_hz_code_abstains_with_a_reason_rather_than_guessing():
    result = classify({"status_code": "HZ_SOMETHING_NEW"})
    assert result.code == HZ_UNCLASSIFIED
    assert result.abstention_reason == "unknown_fault_code"
    # negative control: the *known* spelling of the same signal does classify
    known = classify({"status_code": "HZ_TARGET_AMBIGUOUS"})
    assert known.code == "HZ_TARGET_AMBIGUOUS"
    assert known.abstained is False


def test_a_contradiction_between_equally_specific_rules_abstains():
    result = classify({"availability": "DENIED", "status_code": "TARGET_NOT_FOUND"})
    assert result.code == HZ_UNCLASSIFIED
    assert result.abstention_reason == "conflicting_rules"
    assert len(result.conflicting_rules) >= 2
    # unperturbed: one signal only, and the family is named
    single = classify({"availability": "DENIED"})
    assert single.code == "HZ_PERMISSION_DENIED"
    assert single.abstained is False


@pytest.mark.parametrize(
    "signal,expected",
    [
        ({"status_code": "NO_SPACE_LEFT"}, "HZ_STORAGE_SPACE_INSUFFICIENT"),
        ({"errno": 28}, "HZ_STORAGE_SPACE_INSUFFICIENT"),
        ({"errno": 13}, "HZ_PERMISSION_DENIED"),
        ({"winerror": 5}, "HZ_PERMISSION_DENIED"),
        ({"status_code": "TARGET_AMBIGUOUS"}, "HZ_TARGET_AMBIGUOUS"),
        ({"candidates": ["one", "two"]}, "HZ_TARGET_AMBIGUOUS"),
        ({"errno": 2}, "HZ_TARGET_NOT_FOUND"),
        ({"errno": 2, "operation": "exec"}, "HZ_COMMAND_UNKNOWN"),
        ({"status_code": "CAPABILITY_UNAVAILABLE"}, "HZ_CAPABILITY_UNAVAILABLE"),
        ({"status_code": "UNAVAILABLE"}, "HZ_CAPABILITY_UNAVAILABLE"),
        ({"availability": "DISABLED"}, "HZ_CAPABILITY_DISABLED"),
        ({"status_code": "DISPATCHED_UNCERTAIN"}, "HZ_ADAPTER_INTERRUPTED"),
        ({"exit_code": 143}, "HZ_ADAPTER_INTERRUPTED"),
        ({"errno": 16}, "HZ_RESOURCE_CONTENTION"),
        ({"status_code": "INDEX_STALE"}, "HZ_INDEX_STALE"),
        ({"status_code": "MODEL_OUTAGE"}, "HZ_LANE_UNAVAILABLE"),
        ({"status_code": "HZ_AUTHORITY_EXPIRED"}, "HZ_AUTHORITY_EXPIRED"),
        ({"fault_code": "HZ_POLICY_STANDING_POLICY_REQUIRED"}, "HZ_CAPABILITY_DISABLED"),
        ({"exit_code": 127}, "HZ_COMMAND_UNKNOWN"),
        ({"status_code": "NO_SINK"}, "HZ_AUDIO_UNAVAILABLE"),
        ({"status_code": "UNAVAILABLE", "capability": "audio.speak"}, "HZ_AUDIO_UNAVAILABLE"),
        ({"status_code": "NO_MONITOR"}, "HZ_DISPLAY_UNAVAILABLE"),
        ({"status_code": "UNAVAILABLE", "component": "display"}, "HZ_DISPLAY_UNAVAILABLE"),
        ({"status_code": "VERIFIER_TIMEOUT"}, "HZ_VERIFIER_TIMEOUT"),
        ({"exit_code": 124, "component": "task_verifier"}, "HZ_VERIFIER_TIMEOUT"),
        ({"errno": 19}, "HZ_DEVICE_ABSENT"),
    ],
)
def test_the_classifier_names_the_expected_family(signal, expected):
    result = classify(signal)
    assert result.code == expected
    assert result.abstained is False
    assert result.rule_id in codes_mod.CLASSIFIER_RULE_IDS
    assert result.evidence and result.evidence[0].ref is not None


def test_a_tier_one_status_is_confirmed_while_a_numeric_code_is_only_derived():
    explicit = classify({"status_code": "PERMISSION_DENIED"})
    derived = classify({"errno": 13})
    heuristic = classify({"status_code": "UNAVAILABLE", "capability": "audio.speak"})
    assert explicit.confidence is ConfidenceBand.CONFIRMED_BY_EVIDENCE
    assert explicit.provenance == "confirmed"
    assert derived.confidence is ConfidenceBand.DERIVED_FROM_INPUT
    assert derived.provenance == "inferred"
    assert heuristic.confidence is ConfidenceBand.HEURISTIC
    assert heuristic.provenance == "inferred"
    # negative control: an abstention may not wear a classified band, and a classified
    # code may not wear the abstention band.
    with pytest.raises(ValueError):
        Classification(code="HZ_PERMISSION_DENIED", confidence="INSUFFICIENT_EVIDENCE",
                       rule_id="HZERR_STATUS_PERMISSION_DENIED",
                       evidence=(evidence(),), abstained=False, provenance="inferred")
    with pytest.raises(ValueError):
        Classification(code=HZ_UNCLASSIFIED, confidence="HEURISTIC",
                       rule_id="HZERR_STATUS_PERMISSION_DENIED",
                       evidence=(evidence(),), abstained=False, provenance="inferred")


def test_the_classifier_table_is_unique_and_covers_every_family():
    assert len(set(codes_mod.CLASSIFIER_RULE_IDS)) == len(codes_mod.CLASSIFIER_RULE_IDS)
    # every registry code except the abstention has at least one rule naming it
    targeted = {rule.code for rule in codes_mod._CLASSIFIER_RULES}
    assert targeted == CODE_VALUES - {HZ_UNCLASSIFIED}
    # negative control: a rule that names a code outside the registry cannot be built
    with pytest.raises(codes_mod.ErrorCodeRegistryError):
        Rule("HZERR_TEST_ORPHAN", codes_mod.SignalKind.STATUS, "HZ_NO_SUCH_FAMILY", 1,
             match=frozenset({"x"}))


def test_classification_alone_never_carries_prose_from_the_input():
    result = classify({"raw_excerpt": "No space left on device /home/thomas/big.iso"})
    assert result.code == "HZ_STORAGE_SPACE_INSUFFICIENT"
    dumped = json.dumps(result.to_machine_dict())
    assert "/home" not in dumped
    assert "thomas" not in dumped
    assert "big.iso" not in dumped


def test_the_classifier_is_deterministic_and_stateless():
    first = classify({"errno": 28, "occurred_at": FROZEN})
    second = classify({"errno": 28, "occurred_at": FROZEN})
    assert first.to_machine_dict() == second.to_machine_dict()
    # an unrelated call between them must not change the result
    classify({"status_code": "NO_DEVICE"})
    assert classify({"errno": 28, "occurred_at": FROZEN}).to_machine_dict() == (
        first.to_machine_dict()
    )


def test_a_classification_may_not_credit_a_rule_that_did_not_name_its_family():
    honest = classify({"status_code": "PERMISSION_DENIED"})
    assert honest.rule_id == "HZERR_STATUS_PERMISSION_DENIED"
    # negative control: the same code wearing a different family's rule is refused
    with pytest.raises(codes_mod.ErrorCodeRegistryError):
        Classification(
            code="HZ_DEVICE_ABSENT",
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
            rule_id="HZERR_STATUS_PERMISSION_DENIED",
            evidence=(evidence(),),
            abstained=False,
            provenance="confirmed",
        )
    # negative control: a shape match may not promote itself to a confirmed family
    with pytest.raises(codes_mod.ErrorCodeRegistryError):
        Classification(
            code="HZ_PERMISSION_DENIED",
            confidence=ConfidenceBand.HEURISTIC,
            rule_id=codes_mod.SHAPE_RULE_ID,
            evidence=(evidence(),),
            abstained=False,
            provenance="confirmed",
        )
    # unperturbed: the shape match is exactly what an excerpt classification reports
    shape = classify({"raw_excerpt": "Permission denied"})
    assert shape.rule_id == codes_mod.SHAPE_RULE_ID
    assert shape.provenance == "inferred"


def test_extra_evidence_is_kept_when_there_is_a_family_and_dropped_with_an_abstention():
    """Corroboration is allowed only where the copy may carry evidence at all."""
    shape = explain(
        {"raw_excerpt": "Permission denied"},
        occurrence_id="err-shape",
        raw_detail_ref="evidence/error/raw/err-shape",
        extra_evidence=(evidence("note", "extra"),),
        allowed_recovery_codes=["authority.grant"],
    )
    assert shape.error_code == "HZ_PERMISSION_DENIED"
    assert classify({"raw_excerpt": "Permission denied"}).rule_id == codes_mod.SHAPE_RULE_ID
    # the raw excerpt never becomes copy: only its family and the shape name are present
    assert shape.evidence_statements() == ("shape raw_eacces", "extra")
    assert "Permission denied" not in json.dumps(shape.to_public_dict())
    # negative control: an abstention may carry no evidence, so a caller's extras cannot
    # be smuggled in as "confirmed facts" behind a family that was never assigned
    abstained = explain(
        {"raw_excerpt": "something happened"},
        occurrence_id="err-abstain-evidence",
        raw_detail_ref="evidence/error/raw/err-abstain-evidence",
        extra_evidence=(evidence("note", "extra"),),
    )
    assert abstained.error_code == HZ_UNCLASSIFIED
    assert abstained.confirmed_evidence == ()
    # and a prose fragment is not even constructible as an evidence value
    with pytest.raises(codes_mod.ErrorCodeRegistryError):
        evidence("note", "Permission denied while opening C:\\Users\\thomas")


def test_a_capability_fault_projects_onto_the_registry_through_the_ladder(make_fault):
    denied = classify(make_fault(state=AvailabilityState.DENIED))
    assert denied.code == "HZ_PERMISSION_DENIED"
    selection = classify(
        make_fault(state=AvailabilityState.NEEDS_SELECTION, candidates=("a", "b"))
    )
    assert selection.code == "HZ_TARGET_AMBIGUOUS"
    unavail = classify(
        make_fault(state=AvailabilityState.UNAVAILABLE, capability="audio.speak")
    )
    assert unavail.code == "HZ_AUDIO_UNAVAILABLE"
    # negative control: a fault that is *not* a refusal is not classified as one
    assert classify(make_fault(state=AvailabilityState.AVAILABLE)).code == HZ_UNCLASSIFIED


def test_a_rule_may_not_target_the_abstention_code_or_claim_an_unearned_provenance():
    base = {
        "rule_id": "HZERR_TEST_ONE",
        "signal": codes_mod.SignalKind.STATUS,
        "code": "HZ_DEVICE_ABSENT",
        "tier": 1,
        "match": frozenset({"DEVICE_GONE"}),
    }
    # negative control: a tier-1 rule may not call itself a hypothesis
    with pytest.raises(codes_mod.ErrorCodeRegistryError):
        Rule(**dict(base, provenance="hypothesis"))
    # negative control: an abstention cannot be a rule target
    with pytest.raises(codes_mod.ErrorCodeRegistryError):
        Rule(**dict(base, code=HZ_UNCLASSIFIED))
    # unperturbed
    assert Rule(**base).provenance == "confirmed"
    assert Rule(**dict(base, tier=2)).provenance == "inferred"


def test_safe_template_token_is_the_only_door_into_public_copy():
    assert safe_template_token("git") == "git"
    assert safe_template_token("files.open") == "files.open"
    # negative controls: paths, URLs, addresses, placeholders and long runs are refused
    for bad in (
        r"C:\Users\thomas\tool.exe",
        "C:/Windows/system32/cmd.exe",
        "https://example.invalid/a",
        "someone@example.com",
        REDACTION_PLACEHOLDER,
        "x" * 65,
        "line\nbreak",
        "\ttabbed",
        "",
        None,
        [],
        {"a": 1},
    ):
        assert safe_template_token(bad) is None, bad


def test_a_path_shaped_command_never_reaches_the_copy():
    copy = explain(
        {"exit_code": 127, "command": r"C:\Users\thomas\bin\tool"},
        occurrence_id="err-cmd-1",
        raw_detail_ref="evidence/error/raw/err-cmd-1",
        allowed_recovery_codes=["operator.review"],
    )
    assert copy.error_code == "HZ_COMMAND_UNKNOWN"
    assert "thomas" not in copy.what_happened
    assert "\\" not in copy.what_happened
    # unperturbed: a bare command name is allowed in
    named = explain(
        {"exit_code": 127, "command": "git"},
        occurrence_id="err-cmd-2",
        raw_detail_ref="evidence/error/raw/err-cmd-2",
        allowed_recovery_codes=["operator.review"],
    )
    assert "git" in named.what_happened


def test_evidence_values_reject_a_path_but_accept_a_token():
    # negative control
    with pytest.raises(codes_mod.ErrorCodeRegistryError):
        EvidenceItem(kind="target", value=r"C:\Users\thomas\notes.txt")
    with pytest.raises(codes_mod.ErrorCodeRegistryError):
        EvidenceItem(kind="target", value="https://example.invalid/x")
    # unperturbed
    item = EvidenceItem(kind="target", value="alpha.txt", suffix="selected")
    assert item.statement == "alpha.txt selected"


# -------------------------------------------------------------------- 3. redaction


def test_rule_order_is_pinned_and_each_shape_is_removed():
    assert RULE_NAMES == (
        "pem_private_key",
        "url_credentials",
        "authorization_header",
        "bearer_token",
        "secret_key_name",
        "provider_key",
        "vendor_key",
        "windows_user_profile_path",
        "posix_user_profile_path",
        "email_address",
    )
    cases = {
        "Authorization: Bearer " + SEEDED_SECRETS[4]: SEEDED_SECRETS[4],
        "sk-proj-abcdefghijklmnop": "sk-proj-abcdefghijklmnop",
        r"C:\Users\thomas\Documents": "thomas\\Documents",
        "mail me at thomas.kowalski@jehorizon.com": "thomas.kowalski@jehorizon.com",
        "password: 'hunter2needle'": "hunter2needle",
        "token=ghp_abcdefghijklmnopqrstuvwxyz0123456789": "ghp_abcdefghijklmnop",
        "postgres://liu:s3cr3tpw@db.internal:5432/prod": "s3cr3tpw",
    }
    for text, secret in cases.items():
        result = redact_text(text)
        assert secret not in result.text, text
        assert result.secret_count >= 1, text
        assert result.residual_shapes() == (), text


def test_a_windows_user_profile_path_keeps_the_drive_and_loses_the_identity():
    result = redact_text(r"copying C:\Users\thomas\Documents\project\notes.txt failed")
    assert result.text.startswith("copying C:\\Users\\")
    assert "thomas" not in result.text
    assert "notes.txt" not in result.text
    # negative control: a path with no profile segment is left alone -- redaction is by
    # shape, not a blanket "strip all backslashes"
    plain = redact_text(r"copying D:\build\output\notes.txt failed")
    assert "notes.txt" in plain.text
    assert plain.secret_count == 0


def test_redaction_is_by_shape_and_leaves_an_ordinary_sentence_intact():
    sentence = "The document was not opened because the window title did not match."
    result = redact_text(sentence)
    assert result.text == sentence
    assert result.secret_count == 0
    assert result.rules_applied == ()
    # negative control: the same words with a credential attached are not intact
    assert "password" in redact_text("password=hunter2needle " + sentence).text
    assert "hunter2needle" not in redact_text("password=hunter2needle " + sentence).text


def test_redaction_is_idempotent_and_deterministic():
    for text in (RAWMIX, "nothing secret", "token=sk-abcdefghijklmnop", "a@b.example"):
        once = redact_text(text)
        twice = redact_text(once.text)
        assert twice.text == once.text, text
        assert redact_text(text).text == once.text
        assert twice.residual_shapes() == ()


def test_a_composite_secret_cannot_survive_half_redaction():
    text = f"Authorization: Bearer {SEEDED_SECRETS[0]}"
    result = redact_text(text)
    assert SEEDED_SECRETS[0] not in result.text
    assert "Bearer" not in result.text or result.text.count(REDACTION_PLACEHOLDER) >= 1
    # negative control: dropping the header rule would leave the token -- prove the
    # guard is the rule *set*, by checking the marker recorded which one ran.
    assert "authorization_header" in result.rules_applied


def test_the_stored_copy_is_bounded_and_the_bound_is_enforced_on_construction():
    long_text = "secret token=sk-aaaaaaaaaaaaaaaa " + ("x" * 5000)
    result = redact_text(long_text, max_chars=120)
    assert len(result.text) <= 120
    assert result.truncated is True
    # negative control: a copy over its bound cannot be constructed at all
    with pytest.raises(RedactionError):
        RedactedText(text="y" * 200, max_chars=64)
    # unperturbed
    assert RedactedText(text="y" * 20, max_chars=64).text == "y" * 20


def test_the_bound_and_policy_arguments_are_not_suggestions():
    with pytest.raises(RedactionError):
        redact_text("x", max_chars=10)  # below the floor
    with pytest.raises(RedactionError):
        redact_text("x", max_chars=10**7)  # above the ceiling
    with pytest.raises(RedactionError):
        RedactionPolicy(name="Not An Identifier")
    # unperturbed
    assert redact_text("x", max_chars=64).text == "x"
    assert RedactionPolicy(name="ok-policy", extra_key_names=("pincode",)).max_chars == 2000


def test_a_policy_widens_the_key_list_but_can_never_narrow_it():
    policy = RedactionPolicy(name="wide", extra_key_names=("pincode",))
    assert "password" in policy.key_names and "pincode" in policy.key_names
    result = redact_text("pincode: 123456", policy=policy)
    assert "123456" not in result.text
    # negative control: the default policy does not know that key, and adding a policy
    # cannot remove the defaults
    assert "123456" in redact_text("pincode: 123456").text
    assert policy.extended_with("ssn").key_names >= policy.key_names
    assert RedactionPolicy().key_names <= policy.key_names


def test_structures_are_redacted_key_wise_without_mutating_the_caller_input():
    payload = {
        "authorization": "Bearer " + SEEDED_SECRETS[4],
        "nested": [{"token": SEEDED_SECRETS[0]}, [SEEDED_SECRETS[3]]],
        "count": 3,
        "ok": True,
    }
    snapshot = json.dumps(payload, sort_keys=True)
    result = redact_value(payload)
    assert SEEDED_SECRETS[4] not in json.dumps(result)
    assert SEEDED_SECRETS[0] not in json.dumps(result)
    assert "jehorizon" not in json.dumps(result)
    assert result["count"] == 3 and result["ok"] is True
    # the caller's dict is untouched
    assert json.dumps(payload, sort_keys=True) == snapshot


def test_an_unterminated_private_key_blocks_the_whole_copy_rather_than_leaking_it():
    text = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEA" + "A" * 200
    result = redact_text(text)
    assert result.text == REDACTION_PLACEHOLDER
    assert "b3BlbnNzaC1rZXk" not in result.text
    assert redaction_mod.RESIDUAL_FALLBACK_RULE in result.rules_applied
    # unperturbed: a complete block keeps its markers and loses its body
    closed = (
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n"
        "-----END RSA PRIVATE KEY-----"
    )
    done = redact_text(closed)
    assert "MIIEowIBAAKCAQEA" not in done.text
    assert done.text.startswith("-----BEGIN RSA PRIVATE KEY-----")
    assert done.residual_shapes() == ()


def test_a_classified_copy_contains_no_substring_of_a_seeded_secret(tmp_path):
    record = store_one(tmp_path)
    copy = explain(record, allowed_recovery_codes=sorted(RECOVERY_CODES))
    blobs = [
        json.dumps(copy.to_public_dict(), sort_keys=True),
        json.dumps(copy.to_machine_dict(), sort_keys=True),
        copy.render(),
        json.dumps(record.to_public_dict(), sort_keys=True),
        (tmp_path / "occurrences.jsonl").read_text(encoding="utf-8"),
    ]
    for blob in blobs:
        for secret in SEEDED_SECRETS:
            assert secret not in blob, (blob[:120], secret)
    # and the raw is still bound by a digest over every original byte
    assert record.raw_digest.startswith("sha256:")
    assert len(record.raw_digest) == 71


# -------------------------------------------------------------------- 4. the collector


def test_a_stored_record_round_trips_through_the_log(tmp_path):
    record = store_one(tmp_path)
    log = make_log(tmp_path)
    assert len(log) == 1
    again = log.get(record.occurrence_id)
    assert again is not None
    assert again.record_digest == record.record_digest
    assert tuple(again.observation_refs) == tuple(record.observation_refs)
    # negative control: the reopened record is not a fresh construction -- an edited
    # field is caught by the digest, so a rewrite cannot be smuggled in as a read.
    payload = json.loads(again.as_json_line())
    payload["component"] = "files.delete"
    with pytest.raises(LogIntegrityError):
        OccurrenceRecord.from_payload(payload)
    # unperturbed
    assert OccurrenceRecord.from_payload(json.loads(again.as_json_line())).component == (
        "files.open"
    )


def test_a_replayed_occurrence_id_raises_and_writes_nothing(tmp_path):
    log = make_log(tmp_path)
    record = log.append(
        OccurrenceDraft(
            component="storage.write",
            operation="write",
            target_ref="root://documents",
            raw_detail="ENOSPC",
            exit_code=28,
            occurrence_id="err-once",
            recorded_at=FROZEN,
        ).to_record()
    )
    path = tmp_path / "occurrences.jsonl"
    before = path.read_bytes()
    with pytest.raises(DuplicateOccurrenceError):
        log.append(record)
    assert path.read_bytes() == before, "a rejected append must not touch the log"
    # unperturbed: a different id is a new occurrence
    log.append(
        OccurrenceDraft(
            component="storage.write",
            operation="write",
            target_ref="root://documents",
            raw_detail="ENOSPC",
            exit_code=28,
            occurrence_id="err-twice",
            recorded_at=FROZEN,
        ).to_record()
    )
    assert len(log) == 2


def test_the_log_exposes_no_way_to_rewrite_or_delete_a_stored_record(tmp_path):
    forbidden = ("update", "delete", "remove", "rewrite", "clear", "truncate", "set_", "edit", "pop", "patch")
    offenders = [
        name
        for name in dir(ErrorOccurrenceLog)
        if not name.startswith("__") and any(token in name.lower() for token in forbidden)
    ]
    assert offenders == []
    # negative control: the mutators that do exist only append
    assert {"append", "record", "correlate"} <= {
        name for name in dir(ErrorOccurrenceLog) if not name.startswith("_")
    }
    record = store_one(tmp_path)
    with pytest.raises(dataclasses.FrozenInstanceError):
        record.component = "files.delete"
    with pytest.raises(dataclasses.FrozenInstanceError):
        record.raw_excerpt = "edited after storage"


def test_a_forged_record_digest_is_discarded_and_tampering_is_detected(tmp_path):
    log = make_log(tmp_path)
    record = log.append(
        OccurrenceDraft(
            component="files.open",
            operation="read",
            target_ref="root://documents",
            raw_detail="EACCES",
            exit_code=13,
            status_code="PERMISSION_DENIED",
            occurrence_id="err-tamper",
            recorded_at=FROZEN,
        ).to_record()
    )
    forged = dataclasses.replace(record, record_digest="sha256:" + ("0" * 64))
    assert forged.record_digest != "sha256:" + ("0" * 64)
    assert forged.record_digest == record.record_digest
    # negative control: a caller that edits a stored line cannot keep its own digest
    path = tmp_path / "occurrences.jsonl"
    tampered = json.loads(path.read_text(encoding="utf-8"))
    tampered["operation"] = "delete"
    path.write_text(
        json.dumps(tampered, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    audit = log.verify()
    assert audit.ok is False
    assert audit.digest_mismatches
    # and a log opened on tampered data refuses rather than pretending it is clean
    with pytest.raises(LogIntegrityError):
        make_log(tmp_path)
    # unperturbed: the untouched line verifies
    path.write_text(record.as_json_line() + "\n", encoding="utf-8", newline="\n")
    assert log.verify().ok is True


def test_every_stored_string_is_bounded(tmp_path):
    record = store_one(tmp_path, raw_detail="q" * (STORED_RAW_MAX_CHARS * 4))
    assert len(record.raw_excerpt) <= STORED_RAW_MAX_CHARS
    assert record.raw_truncated is True
    for name, value in record.to_public_dict().items():
        if isinstance(value, str):
            assert len(value) <= STORED_RAW_MAX_CHARS, name
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    assert len(item) <= collector_mod.REF_MAX_CHARS, name
    # negative control: an over-long identifier is refused outright
    with pytest.raises(CollectorError):
        OccurrenceDraft(
            component="c" * 200,
            operation="read",
            target_ref="root://x",
            raw_detail="x",
            exit_code=1,
        )
    # unperturbed
    assert OccurrenceDraft(
        component="files.open", operation="read", target_ref="root://x", raw_detail="x",
        exit_code=1,
    ).component == "files.open"


def test_an_occurrence_must_carry_a_stable_status_or_exit_code(tmp_path):
    with pytest.raises(CollectorError):
        OccurrenceDraft(
            component="files.open",
            operation="read",
            target_ref="root://x",
            raw_detail="boom",
        ).to_record()
    # unperturbed: either one satisfies it
    for kwargs in ({"exit_code": 1}, {"status_code": "PERMISSION_DENIED"},
                   {"error_code": "HZ_PERMISSION_DENIED"}):
        record = OccurrenceDraft(
            component="files.open", operation="read", target_ref="root://x",
            raw_detail="boom", occurrence_id="err-status", recorded_at=FROZEN, **kwargs
        ).to_record()
        assert record.record_digest.startswith("sha256:")


def test_refs_are_opaque_pointers_never_filesystem_paths():
    assert raw_ref_for("err-1") == "evidence/error/raw/err-1"
    with pytest.raises(CollectorError):
        raw_ref_for(r"C:\Users\thomas\secret.log")
    with pytest.raises(CollectorError):
        OccurrenceDraft(
            component="files.open",
            operation="read",
            target_ref="root://x",
            exit_code=1,
            observation_refs=(r"C:\evidence\raw.log",),
        ).to_record()
    # unperturbed
    assert OccurrenceDraft(
        component="files.open",
        operation="read",
        target_ref="root://x",
        exit_code=1,
        observation_refs=("evidence/window-identity",),
    ).to_record().observation_refs == ("evidence/window-identity",)


def test_the_raw_ref_must_be_derived_from_the_occurrence_id():
    good = OccurrenceDraft(
        component="files.open", operation="read", target_ref="root://x", exit_code=1,
        raw_detail="x", occurrence_id="err-derived", recorded_at=FROZEN,
    ).to_record()
    assert good.raw_ref == raw_ref_for("err-derived")
    with pytest.raises(CollectorError):
        dataclasses.replace(good, raw_ref="evidence/error/raw/err-someone-elses")
    # unperturbed: replacing it with the same derived value is fine
    assert dataclasses.replace(good, raw_ref=raw_ref_for("err-derived")).raw_ref.endswith(
        "err-derived"
    )


def test_correlation_appends_a_new_line_and_cannot_edit_the_occurrence(tmp_path):
    log = make_log(tmp_path)
    record = log.append(
        OccurrenceDraft(
            component="files.open",
            operation="read",
            target_ref="root://x",
            exit_code=13,
            status_code="PERMISSION_DENIED",
            raw_detail="EACCES",
            occurrence_id="err-corr",
            recorded_at=FROZEN,
        ).to_record()
    )
    path = tmp_path / "occurrences.jsonl"
    first_line = path.read_text(encoding="utf-8").splitlines()[0]
    log.correlate(record.occurrence_id, ["evidence/target-reopen"], note="reopened")
    assert path.read_text(encoding="utf-8").splitlines()[0] == first_line
    stored = log.get(record.occurrence_id)
    assert stored.observation_refs == ()  # unchanged, despite the correlation
    assert log.read_correlations(record.occurrence_id) == (("evidence/target-reopen",),)
    audit = log.verify()
    assert audit.correlations == 1 and audit.ok
    # negative control: correlating something that was never stored is refused
    with pytest.raises(CollectorError):
        log.correlate("err-never-stored", ["evidence/x"])
    with pytest.raises(CollectorError):
        CorrelationRecord(occurrence_id="err-corr", observation_refs=())


def test_the_log_refuses_a_relative_or_missing_root(tmp_path):
    with pytest.raises(CollectorError):
        ErrorOccurrenceLog("relative/dir")
    with pytest.raises(CollectorError):
        ErrorOccurrenceLog(tmp_path / "not-created")
    # unperturbed
    assert ErrorOccurrenceLog(tmp_path).root == tmp_path.resolve()


def test_reopening_a_log_with_a_duplicate_id_refuses_to_open(tmp_path):
    record = store_one(tmp_path)
    line = record.as_json_line()
    (tmp_path / "occurrences.jsonl").write_text(
        line + "\n" + line + "\n", encoding="utf-8", newline="\n"
    )
    with pytest.raises(LogIntegrityError):
        make_log(tmp_path)
    # unperturbed: a single copy opens fine
    (tmp_path / "occurrences.jsonl").write_text(line + "\n", encoding="utf-8", newline="\n")
    assert len(make_log(tmp_path)) == 1


def test_the_stored_target_identity_is_redacted_but_a_registered_ref_survives(tmp_path):
    record = store_one(tmp_path, target_ref=SEEDED_SECRETS[6] + "\\notes.txt")
    assert "thomas" not in record.target_ref
    ok = OccurrenceDraft(
        component="files.open",
        operation="read",
        target_ref="registered-file://documents/alpha.txt",
        exit_code=1,
        occurrence_id="err-registered",
        recorded_at=FROZEN,
    ).to_record()
    assert ok.target_ref == "registered-file://documents/alpha.txt"


def test_signals_are_bounded_typed_and_never_hold_a_secret(tmp_path):
    draft = OccurrenceDraft(
        component="task_verifier",
        operation="verify",
        target_ref="root://x",
        exit_code=124,
        signals={"errno": 110, "note": "token=" + SEEDED_SECRETS[0], "candidates": 3},
        occurrence_id="err-signals",
        recorded_at=FROZEN,
    )
    # negative control: a non-scalar signal value is refused
    with pytest.raises(CollectorError):
        dataclasses.replace(draft, signals={"nested": {"a": 1}}).to_record()
    record = draft.to_record()
    assert record.signals["errno"] == 110
    assert SEEDED_SECRETS[0] not in json.dumps(dict(record.signals))
    # unperturbed
    assert record.signals["candidates"] == 3


# ------------------------------------------------------------------ 5. the explanation


def test_the_public_contract_is_section_9s_twelve_fields_plus_the_two_adds():
    copy = build()
    payload = copy.to_public_dict()
    assert tuple(payload) == PUBLIC_FIELDS
    assert set(payload) == set(PUBLIC_FIELDS)
    assert len(PUBLIC_FIELDS) == 14
    # section 9's twelve, verbatim
    assert set(PUBLIC_FIELDS) >= {
        "schema_version",
        "occurrence_id",
        "error_code",
        "title",
        "what_happened",
        "impact",
        "confirmed_evidence",
        "likely_cause",
        "confidence",
        "next_actions",
        "repairability",
        "raw_detail_ref",
    }
    # and section 13 #15's two adds, exactly
    assert set(PUBLIC_FIELDS) - {
        "schema_version",
        "occurrence_id",
        "error_code",
        "title",
        "what_happened",
        "impact",
        "confirmed_evidence",
        "likely_cause",
        "confidence",
        "next_actions",
        "repairability",
        "raw_detail_ref",
    } == {"provenance", "allowed_recovery_codes"}
    # negative control: a stray extra field is not silently published
    assert "suppressed_actions" not in payload
    assert "facts" not in payload
    assert payload["schema_version"] == ERROR_SCHEMA_VERSION


def test_the_worked_example_from_section_9_is_reproducible():
    copy = Explanation(
        occurrence_id="err-unique-id",
        error_code="HZ_STORAGE_SPACE_INSUFFICIENT",
        provenance="confirmed",
        confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
        confirmed_evidence=(
            EvidenceItem(
                kind="bytes_free",
                value="2.1",
                unit="GB",
                suffix="free",
                ref=EvidenceRef(
                    ref="evidence/space", source="observed", digest="a" * 64,
                    observed_at=FROZEN,
                ),
            ),
            EvidenceItem(
                kind="bytes_required",
                value="5.4",
                unit="GB",
                suffix="required",
                ref=EvidenceRef(
                    ref="evidence/manifest", source="observed", digest="b" * 64,
                    observed_at=FROZEN,
                ),
            ),
        ),
        likely_cause=None,
        next_actions=("files.review_large",),
        raw_detail_ref="evidence/error/raw",
        allowed_recovery_codes=frozenset(
            {"files.review_large", "errors.expand_raw", "operator.review"}
        ),
    )
    payload = copy.to_public_dict()
    assert payload["error_code"] == "HZ_STORAGE_SPACE_INSUFFICIENT"
    assert payload["confirmed_evidence"] == ["2.1 GB free", "5.4 GB required"]
    assert payload["likely_cause"] is None
    assert payload["confidence"] == ConfidenceBand.CONFIRMED_BY_EVIDENCE.value
    assert payload["next_actions"] == ["files.review_large"]
    assert payload["repairability"] == "operator_action_required"
    assert payload["raw_detail_ref"] == "evidence/error/raw"
    # the two adds are present and say what section 9's example could not: these are
    # confirmed facts, and the cause is *not* claimed.
    assert payload["provenance"] == "confirmed"
    assert "allowed_recovery_codes" in payload


def test_automation_reads_the_machine_view_and_never_the_prose():
    copy = build(likely_cause="The account this task runs as may not read that share.")
    machine = copy.to_machine_dict()
    assert set(machine) == set(MACHINE_FIELDS)
    assert machine["error_code"] == "HZ_PERMISSION_DENIED"
    assert machine["provenance"] == "confirmed"
    assert machine["confidence"] == ConfidenceBand.CONFIRMED_BY_EVIDENCE.value
    assert isinstance(machine["evidence"], list) and machine["evidence"][0]["kind"]
    assert machine["next_actions"] == ["authority.grant", "errors.expand_raw"]
    # negative control: no prose field, and no prose *value*, is reachable here
    for banned in ("title", "what_happened", "impact", "repairability", "raw_detail_ref"):
        assert banned not in machine
    dumped = json.dumps(machine)
    public = copy.to_public_dict()
    for field in ("title", "what_happened", "impact"):
        assert public[field] not in dumped


def test_a_named_cause_requires_both_a_band_and_an_evidence_ref():
    # unperturbed
    assert build(likely_cause="The share permissions exclude this account.").likely_cause
    # negative control 1: insufficient evidence may not carry a cause
    with pytest.raises(ExplanationInvariantError) as exc:
        build(
            likely_cause="The share permissions exclude this account.",
            confidence=ConfidenceBand.HEURISTIC,
            provenance="inferred",
            confirmed_evidence=(),
        )
    assert "cause_without_evidence" in exc.value.violations
    # negative control 2: a cause at the abstention band
    with pytest.raises(ExplanationInvariantError) as exc:
        Explanation(
            occurrence_id="err-cause",
            error_code=HZ_UNCLASSIFIED,
            provenance="hypothesis",
            confidence=ConfidenceBand.INSUFFICIENT_EVIDENCE,
            likely_cause="Probably the network.",
        )
    assert "abstention_carries_a_cause" in exc.value.violations


def test_an_unknown_cause_stays_literal_null_and_unclassified_cannot_assert_one():
    abstained = explain(
        {"nothing": "useful"},
        occurrence_id="err-abstain",
        raw_detail_ref="evidence/error/raw/err-abstain",
        allowed_recovery_codes=["operator.review"],
    )
    assert abstained.likely_cause is None
    assert abstained.error_code == HZ_UNCLASSIFIED
    assert abstained.provenance == "hypothesis"
    assert abstained.confidence is ConfidenceBand.INSUFFICIENT_EVIDENCE
    assert abstained.to_public_dict()["confirmed_evidence"] == []
    # negative control: an explanation head cannot bolt a cause onto an abstention
    with pytest.raises(ExplanationInvariantError) as exc:
        explain(
            {"nothing": "useful"},
            occurrence_id="err-abstain",
            raw_detail_ref="evidence/error/raw/err-abstain",
            likely_cause="It is probably the proxy.",
        )
    assert exc.value.violations  # either the raise below or the violation codes
    # unperturbed: the same cause on a classified code is accepted
    assert build(likely_cause="The share permissions exclude this account.").likely_cause


def test_a_cause_may_not_be_a_pasted_log_fragment_or_carry_a_path():
    good = build(likely_cause="The free space on the volume is below the staged size.")
    assert good.likely_cause.endswith(".")
    for bad in (
        r"OSError: [Errno 28] No space left on device: 'C:\Users\thomas'",
        "no space left on device",
        "see https://support.example.invalid/28",
        "user@example.com reported it.",
    ):
        with pytest.raises(ExplanationInvariantError) as exc:
            build(likely_cause=bad)
        assert set(exc.value.violations) & {
            "copy_field_invalid",
            "prose_contains_path_or_url",
            "cause_not_a_sentence",
        }, bad


def test_next_actions_are_filtered_by_the_callers_allowed_set_and_never_rewritten():
    allowed = frozenset({"errors.expand_raw", "operator.review"})
    copy = Explanation(
        occurrence_id="err-actions",
        error_code="HZ_TARGET_NOT_FOUND",
        provenance="inferred",
        confidence=ConfidenceBand.DERIVED_FROM_INPUT,
        confirmed_evidence=(evidence(),),
        next_actions=("files.list_targets", "index.refresh", "errors.expand_raw"),
        allowed_recovery_codes=allowed,
    )
    assert copy.next_actions == ("errors.expand_raw",)
    assert set(copy.suppressed_actions) == {"files.list_targets", "index.refresh"}
    assert copy.diagnostics()["suppressed_actions"] == ["files.list_targets", "index.refresh"]
    # the suppression is not published in the copy a head or a UI reads
    assert "suppressed_actions" not in json.dumps(copy.to_public_dict())
    # unperturbed: allowed codes survive in the caller's own order, deduplicated
    kept = Explanation(
        occurrence_id="err-actions",
        error_code="HZ_TARGET_NOT_FOUND",
        provenance="inferred",
        confidence=ConfidenceBand.DERIVED_FROM_INPUT,
        confirmed_evidence=(evidence(),),
        next_actions=("index.refresh", "index.refresh", "errors.expand_raw"),
        allowed_recovery_codes=allowed | {"index.refresh"},
    )
    assert kept.next_actions == ("index.refresh", "errors.expand_raw")
    assert kept.suppressed_actions == ()


def test_an_invented_recovery_capability_is_refused_rather_than_dropped():
    with pytest.raises(ExplanationInvariantError) as exc:
        build(allowed_recovery_codes=frozenset({"shutdown.everything"}))
    assert "allowed_recovery_codes_unknown" in exc.value.violations
    # negative control on the other side: a *known* capability is accepted, and one that
    # is merely not proposed is recorded as suppressed rather than being kept quietly.
    copy = build(next_actions=("authority.grant", "task.abort"))
    assert copy.next_actions == ("authority.grant",)
    assert copy.suppressed_actions == ("task.abort",)


def test_a_caller_cannot_supply_the_copy_the_registry_owns():
    for field in ("title", "what_happened", "impact", "repairability", "suppressed_actions"):
        with pytest.raises(TypeError):
            Explanation(
                occurrence_id="err-forge",
                error_code="HZ_PERMISSION_DENIED",
                provenance="confirmed",
                confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
                confirmed_evidence=(evidence(),),
                **{field: "I am definitely a confirmed fact"},
            )
    # unperturbed: the values come from the registry alone
    copy = build()
    assert copy.title == ERROR_CODES["HZ_PERMISSION_DENIED"].title
    assert copy.repairability == ERROR_CODES["HZ_PERMISSION_DENIED"].repairability


def test_provenance_and_confidence_are_separate_required_axes():
    with pytest.raises(TypeError):
        Explanation(occurrence_id="err-axes", error_code="HZ_PERMISSION_DENIED")
    # both accepted spellings of the band, because the ladder is a str-valued enum
    for value in (ConfidenceBand.DERIVED_FROM_INPUT, "DERIVED_FROM_INPUT"):
        copy = Explanation(
            occurrence_id="err-axes",
            error_code="HZ_PERMISSION_DENIED",
            provenance="inferred",
            confidence=value,
            confirmed_evidence=(evidence(),),
        )
        assert copy.confidence is ConfidenceBand.DERIVED_FROM_INPUT
    # negative controls: an unknown provenance, an unknown band, and a mismatched pair
    with pytest.raises(ExplanationInvariantError) as exc:
        build(provenance="definitely")
    assert "provenance_unknown" in exc.value.violations
    with pytest.raises(ValueError):
        build(confidence="PROBABLY")
    with pytest.raises(ExplanationInvariantError) as exc:
        build(provenance="inferred")
    assert "provenance_band_mismatch" in exc.value.violations
    with pytest.raises(ExplanationInvariantError) as exc:
        build(provenance="hypothesis", confidence=ConfidenceBand.HEURISTIC,
              confirmed_evidence=())
    assert set(exc.value.violations) & {"classified_without_evidence"}


def test_confirmed_provenance_requires_authoritative_evidence():
    not_trusted = make_evidence(
        "retrieved_note",
        "index_stale",
        ref="evidence/retrieved",
        source="retrieved",
        trust="untrusted",
        observed_at=FROZEN,
    )
    assert not_trusted.authoritative is False
    # unperturbed: an observed, trusted ref is authoritative
    assert evidence().authoritative is True
    with pytest.raises(ExplanationInvariantError) as exc:
        build(confirmed_evidence=(not_trusted,))
    assert "confirmed_without_authoritative_evidence" in exc.value.violations


def test_no_public_field_may_carry_a_path_or_a_url(tmp_path):
    copy = explain(
        {"status_code": "HZ_TARGET_NOT_FOUND", "command": r"C:\Users\thomas\secret.docx"},
        occurrence_id="err-path",
        raw_detail_ref="evidence/error/raw/err-path",
        allowed_recovery_codes=sorted(RECOVERY_CODES),
        extra_evidence=(evidence("target", "alpha_txt"),),
    )
    payload = copy.to_public_dict()
    for name in ("title", "what_happened", "impact", "likely_cause"):
        value = payload.get(name)
        if isinstance(value, str):
            assert not re.search(r"[\\/]|[A-Za-z]:[\\/]|://|@", value), (name, value)
    for statement in payload["confirmed_evidence"]:
        assert not re.search(r"[\\/]|://|@", statement), statement
    assert "thomas" not in json.dumps(payload)
    # the raw pointer is an opaque reference, not a path
    assert "\\" not in payload["raw_detail_ref"]
    with pytest.raises(ExplanationInvariantError) as exc:
        build(raw_detail_ref=r"C:\evidence\raw.log")
    assert "raw_detail_ref_invalid" in exc.value.violations


def test_an_occurrence_id_cannot_be_forged_or_invented_by_the_explainer():
    with pytest.raises(ExplanationInvariantError):
        build(occurrence_id=r"C:\Users\thomas\err")
    with pytest.raises(ExplanationInvariantError):
        build(occurrence_id="")
    with pytest.raises(ExplanationInvariantError):
        explain({"errno": 28}, raw_detail_ref="evidence/error/raw")
    # unperturbed
    assert build(occurrence_id="err-fine-1").occurrence_id == "err-fine-1"


def test_explain_derives_the_identity_and_pointer_from_a_stored_record(tmp_path):
    record = store_one(tmp_path)
    copy = explain(record, allowed_recovery_codes=["errors.expand_raw"])
    assert copy.occurrence_id == record.occurrence_id
    assert copy.raw_detail_ref == record.raw_ref
    assert copy.error_code == "HZ_PERMISSION_DENIED"
    # negative control: an explanation for a different occurrence cannot borrow the
    # record's pointer silently -- an explicit override still has to be a valid pointer
    with pytest.raises(ExplanationInvariantError):
        explain(record, raw_detail_ref="https://example.invalid/raw")


def test_the_public_copy_is_json_serialisable_and_bounded(tmp_path):
    payload_sizes = []
    for code in sorted(CODE_VALUES - {HZ_UNCLASSIFIED}):
        copy = Explanation(
            occurrence_id="err-each-code",
            error_code=code,
            provenance="inferred",
            confidence=ConfidenceBand.DERIVED_FROM_INPUT,
            confirmed_evidence=(evidence("status_code", code),),
            allowed_recovery_codes=ERROR_CODES[code].default_recovery_codes
            | {"errors.expand_raw", "operator.review"},
        )
        payload = copy.to_public_dict()
        assert set(payload) == set(PUBLIC_FIELDS)
        text = json.dumps(payload, ensure_ascii=False)
        assert len(text) < 4000, code
        assert REDACTION_PLACEHOLDER not in text
        payload_sizes.append(len(text))
    # the abstention shape is the one copy that must carry no evidence at all
    abstained = Explanation(
        occurrence_id="err-each-code",
        error_code=HZ_UNCLASSIFIED,
        provenance="hypothesis",
        confidence=ConfidenceBand.INSUFFICIENT_EVIDENCE,
    )
    assert abstained.to_public_dict()["confirmed_evidence"] == []
    assert abstained.to_public_dict()["likely_cause"] is None
    assert len(payload_sizes) == len(CODE_VALUES) - 1
    # negative control: a fabricated code is not in the accepted set
    assert "HZ_NOT_A_CODE" not in CODE_VALUES


def test_the_full_pipeline_records_classifies_and_explains(tmp_path):
    log = make_log(tmp_path)
    result = collector_report(log)
    assert result.record.occurrence_id in log.occurrence_ids()
    assert result.classification.code == result.explanation.error_code
    assert result.explanation.to_public_dict()["error_code"] == "HZ_STORAGE_SPACE_INSUFFICIENT"
    audit = log.verify()
    assert audit.ok and audit.occurrences == 1
    # negative control: the same failure again is a new occurrence, not an edit
    with pytest.raises(DuplicateOccurrenceError):
        collector_report(log)


def collector_report(log):
    from li.errors import report

    return report(
        log,
        component="storage.write",
        operation="write",
        target_ref="root://staging",
        raw_detail="ENOSPC: no space left on device; contact " + SEEDED_SECRETS[3],
        exit_code=28,
        status_code="HZ_STORAGE_SPACE_INSUFFICIENT",
        allowed_recovery_codes=["storage.free_space", "operator.review"],
        occurrence_id="err-pipeline-1",
        recorded_at=FROZEN,
    )


def test_a_replayed_identical_failure_gets_a_distinct_occurrence_id(tmp_path):
    log = make_log(tmp_path)
    first = collector_report(log)
    second_record = log.record(
        component="storage.write",
        operation="write",
        target_ref="root://staging",
        raw_detail="ENOSPC: no space left on device (second)",
        exit_code=28,
        status_code="HZ_STORAGE_SPACE_INSUFFICIENT",
        recorded_at=FROZEN,
    )
    assert first.record.occurrence_id != second_record.occurrence_id
    assert len(log) == 2


def test_confidence_uses_the_lane_ladder_and_not_a_parallel_one():
    bands = {
        Explanation(
            occurrence_id="err-band",
            error_code=code,
            provenance="inferred",
            confidence=ConfidenceBand.HEURISTIC,
            confirmed_evidence=(evidence("status_code", code),),
        ).confidence
        for code in sorted(CODE_VALUES - {HZ_UNCLASSIFIED})
    }
    assert bands == {ConfidenceBand.HEURISTIC}
    assert set(CONFIDENCE_BANDS) == {band.value for band in ConfidenceBand}
    # negative control: "confirmed" as section 9's illustrative JSON spells it is not a
    # band, so a copy cannot quietly introduce a second confidence vocabulary.
    with pytest.raises(ValueError):
        build(confidence="confirmed")
    with pytest.raises(ValueError):
        build(confidence="high")


def test_an_explanation_of_an_interrupted_effect_never_claims_nothing_happened():
    copy = build(error_code="HZ_ADAPTER_INTERRUPTED", provenance="inferred",
                 confidence=ConfidenceBand.HEURISTIC)
    assert "Nothing was changed." not in copy.impact
    assert ERROR_CODES["HZ_ADAPTER_INTERRUPTED"].effect == "unknown"
    # unperturbed: a refusal really does say so
    refused = build(error_code="HZ_PERMISSION_DENIED")
    assert refused.impact.endswith("Nothing was changed.")


def test_a_head_can_be_handed_a_copy_that_is_already_bounded_and_redacted(tmp_path):
    """The §9 order: redaction happens before the copy exists, so a head gets the copy."""
    record = store_one(tmp_path)
    copy = explain(record, allowed_recovery_codes=sorted(RECOVERY_CODES))
    public = copy.to_public_dict()
    assert public["error_code"] in CODE_VALUES
    assert public["provenance"] in PROVENANCE_VOCABULARY
    assert public["repairability"] in REPAIRABILITY_VOCABULARY
    assert all(action in RECOVERY_CODES for action in public["next_actions"])
    assert all(
        code in RECOVERY_CODES for code in public["allowed_recovery_codes"]
    )
    assert record.raw_excerpt and REDACTION_PLACEHOLDER in record.raw_excerpt
    # the copy never carries the raw text at all, only its pointer and digest
    assert record.raw_excerpt not in json.dumps(public)


# ------------------------------------------------- 6. cross-cutting pipeline checks


def test_the_copy_for_a_family_is_identical_whatever_the_raw_text_said():
    """The copy is a function of the code, so raw text cannot leak into it."""
    one = explain(
        {"raw_excerpt": "No space left on device while writing /home/thomas/backup.tar"},
        occurrence_id="err-twin-a",
        raw_detail_ref="evidence/error/raw/err-twin-a",
    )
    other = explain(
        {"errno": 28},
        occurrence_id="err-twin-b",
        raw_detail_ref="evidence/error/raw/err-twin-b",
    )
    assert one.error_code == other.error_code == "HZ_STORAGE_SPACE_INSUFFICIENT"
    for field in ("title", "what_happened", "impact", "repairability"):
        assert one.to_public_dict()[field] == other.to_public_dict()[field], field
    # negative control: a different family really does say something different
    different = explain(
        {"errno": 19},
        occurrence_id="err-twin-c",
        raw_detail_ref="evidence/error/raw/err-twin-c",
    )
    assert different.to_public_dict()["title"] != one.to_public_dict()["title"]


def test_the_log_is_jsonl_and_carries_every_field_section_nine_names(tmp_path):
    record = store_one(tmp_path)
    record_id = record.occurrence_id
    make_log(tmp_path).correlate(record.occurrence_id, ["evidence/target-reopen"])
    lines = (tmp_path / "occurrences.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    payloads = [json.loads(line) for line in lines]
    for payload in payloads:
        assert payload["record_type"] in (
            collector_mod.RECORD_TYPE_OCCURRENCE,
            collector_mod.RECORD_TYPE_OBSERVATION,
        )
    stored = payloads[0]
    assert stored["record_type"] == collector_mod.RECORD_TYPE_OCCURRENCE
    # §9's collector row, field by field
    assert stored["occurrence_id"] == record.occurrence_id
    assert stored["recorded_at"] == FROZEN                       # timestamp
    assert stored["component"] == "files.open"                   # component
    assert stored["operation"] == "read"                         # operation
    assert stored["target_ref"]                                  # target identity
    assert stored["exit_code"] == 13                             # stable exit code
    assert stored["status_code"] == "PERMISSION_DENIED"          # stable status
    assert stored["observation_refs"] == ["evidence/window-identity"]
    assert stored["raw_ref"] == raw_ref_for(record.occurrence_id)
    assert payloads[1]["record_type"] == collector_mod.RECORD_TYPE_OBSERVATION
    # negative control: a line that is not a record is refused rather than ignored --
    # the reader only ever yields occurrences, and the audit counts the stranger.
    (tmp_path / "occurrences.jsonl").write_text(
        "\n".join(lines + ['{"record_type": "hz.bogus"}']) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    log = make_log(tmp_path)
    assert [record.occurrence_id for record in log.read()] == [record_id]
    assert log.verify().unknown_record_types == 1
    assert log.verify().ok is False


def test_append_refuses_anything_that_is_not_an_occurrence(tmp_path):
    log = make_log(tmp_path)
    for bogus in (None, "record", 7, {"occurrence_id": "err-x"}, CorrelationRecord(
        occurrence_id="err-x", observation_refs=("evidence/a",)
    )):
        with pytest.raises(CollectorError):
            log.append(bogus)
    # unperturbed: a real draft appends
    assert log.append(
        OccurrenceDraft(
            component="files.open", operation="read", target_ref="root://x",
            exit_code=1, occurrence_id="err-ok", recorded_at=FROZEN,
        )
    ).occurrence_id == "err-ok"


def test_a_caller_that_has_not_granted_recovery_gets_no_suggestions(tmp_path):
    copy = explain({"errno": 28}, occurrence_id="err-none",
                   raw_detail_ref="evidence/error/raw/err-none")
    assert copy.next_actions == ()
    assert copy.allowed_recovery_codes == frozenset()
    # the registry still proposed them; the caller's silence suppressed them visibly
    assert set(copy.suppressed_actions) == set(
        ERROR_CODES["HZ_STORAGE_SPACE_INSUFFICIENT"].default_recovery_codes
    )
    # unperturbed: once granted, they appear
    granted = explain({"errno": 28}, occurrence_id="err-none",
                      raw_detail_ref="evidence/error/raw/err-none",
                      allowed_recovery_codes=["storage.free_space"])
    assert granted.next_actions == ("storage.free_space",)


def test_a_real_authority_fault_from_the_policy_layer_needs_no_parallel_code(
    make_authority, make_step
):
    expired = make_authority(expiry="2020-01-01T00:00:00+00:00")
    fault = expired.covers(make_step())
    assert isinstance(fault, CapabilityFault)
    assert fault.code == "HZ_AUTHORITY_EXPIRED"
    result = classify(fault)
    assert result.code == "HZ_AUTHORITY_EXPIRED"
    assert result.availability_state is AvailabilityState.DENIED
    # negative control: the same step under a live authority is not an error at all
    assert make_authority().covers(make_step()) is None
    assert classify(make_authority().covers(make_step())).code == HZ_UNCLASSIFIED


def test_a_policy_refusal_that_is_not_a_registry_code_still_finds_a_family(
    make_authority, make_step
):
    narrow = make_authority(capabilities=("files.list",))
    fault = narrow.covers(make_step(capability="files.open"))
    assert fault is not None and fault.code not in CODE_VALUES
    assert classify(fault).code == "HZ_PERMISSION_DENIED"


def test_machine_evidence_is_typed_and_bound_to_a_digest():
    copy = build()
    machine = copy.to_machine_dict()
    entry = machine["evidence"][0]
    assert entry["kind"] == "status_code"
    assert entry["value"] == "PERMISSION_DENIED"
    assert entry["ref"] == "evidence/error/signal"
    assert entry["digest"].startswith("sha256:") and len(entry["digest"]) == 71
    assert entry["observed_at"] == FROZEN
    assert entry["source"] in EvidenceSource
    assert entry["trust"] == "trusted"
    # negative control: an evidence item with no ref cannot make a cause claimable
    bare = EvidenceItem(kind="note", value="observed")
    assert bare.has_ref is False
    with pytest.raises(ExplanationInvariantError) as exc:
        build(confirmed_evidence=(bare,), likely_cause="The account may not read it.")
    assert "cause_without_evidence" in exc.value.violations


def test_a_stored_record_can_be_re_explained_identically_after_a_reopen(tmp_path):
    log = make_log(tmp_path)
    record = log.append(
        OccurrenceDraft(
            component="audio.speak",
            operation="start",
            target_ref="registered-app://voice",
            raw_detail="No default sink available for " + SEEDED_SECRETS[3],
            status_code="NO_SINK",
            occurrence_id="err-reopen",
            recorded_at=FROZEN,
        ).to_record()
    )
    first = explain(record, allowed_recovery_codes=["audio.select_device"])
    reopened = make_log(tmp_path).get("err-reopen")
    assert reopened is not None
    second = explain(reopened, allowed_recovery_codes=["audio.select_device"])
    assert first.to_public_dict() == second.to_public_dict()
    assert first.error_code == "HZ_AUDIO_UNAVAILABLE"
    # negative control: the reopened copy still carries no secret substring
    assert SEEDED_SECRETS[3] not in json.dumps(second.to_public_dict())


def test_a_caller_cannot_promote_confidence_that_the_classifier_did_not_earn():
    derived = classify({"errno": 13})
    assert derived.confidence is ConfidenceBand.DERIVED_FROM_INPUT
    assert derived.provenance == "inferred"
    # negative control: asking for the confirmed band on a derived classification is
    # refused, not quietly granted and not quietly downgraded either
    with pytest.raises(ExplanationInvariantError) as exc:
        explain(
            {"errno": 13},
            occurrence_id="err-promote",
            raw_detail_ref="evidence/error/raw/err-promote",
            confidence=ConfidenceBand.CONFIRMED_BY_EVIDENCE,
        )
    assert "provenance_band_mismatch" in exc.value.violations
    # unperturbed: the classifier's own pair is accepted unchanged
    accepted = explain(
        {"errno": 13},
        occurrence_id="err-promote",
        raw_detail_ref="evidence/error/raw/err-promote",
    )
    assert accepted.confidence is ConfidenceBand.DERIVED_FROM_INPUT
    assert accepted.provenance == "inferred"
    # a step *down* is refused too: the axis belongs to the classifier, and rewriting it
    # in either direction would put a pair on the wire that nobody earned
    with pytest.raises(ExplanationInvariantError) as lowered:
        explain(
            {"status_code": "PERMISSION_DENIED"},
            occurrence_id="err-humble",
            raw_detail_ref="evidence/error/raw/err-humble",
            confidence=ConfidenceBand.HEURISTIC,
        )
    assert "provenance_band_mismatch" in lowered.value.violations
    # and evidence that is not authoritative cannot back a confirmed provenance
    with pytest.raises(ExplanationInvariantError) as exc:
        build(
            confirmed_evidence=(EvidenceItem(
                kind="note", value="inferred_only",
                ref=EvidenceRef(ref="evidence/note", source="predicted", digest="d" * 64,
                                observed_at=FROZEN),
            ),)
        )
    assert "confirmed_without_authoritative_evidence" in exc.value.violations


def test_the_contract_is_publishable_as_data_for_a_reviewer():
    registry = codes_mod.registry_integrity_report()
    assert registry["code_count"] == len(CODE_VALUES)
    assert registry["abstention_code"] == HZ_UNCLASSIFIED
    assert set(registry["codes"]) == set(CODE_VALUES)
    assert registry["repairability_vocabulary"] == sorted(REPAIRABILITY_VOCABULARY)
    assert registry["provenance_vocabulary"] == sorted(PROVENANCE_VOCABULARY)
    assert registry["effect_claims"] == sorted(EFFECT_CLAIMS)
    assert set(registry["rule_ids"]) == set(codes_mod.CLASSIFIER_RULE_IDS)
    assert codes_mod.BASELINE_RECOVERY_CODES <= RECOVERY_CODES
    # ``AVAILABLE`` is the one ladder state no error may wear: an error copy that
    # projected a success state would be the §13 #3 violation this table prevents.
    assert registry["states_unused"] == [AvailabilityState.AVAILABLE.value]
    assert set(registry["states_used"]) <= set(AVAILABILITY_STATES)
    shape = explain_mod.public_shape_report()
    assert shape["public_keys"] == sorted(PUBLIC_FIELDS)
    assert shape["machine_keys"] == sorted(MACHINE_FIELDS)
    assert set(shape["violation_codes"]) <= set(explain_mod.VIOLATION_CODES)
    assert shape["sample"]["error_code"] == "HZ_STORAGE_SPACE_INSUFFICIENT"
    assert shape["schema_version"] == ERROR_SCHEMA_VERSION
    # negative control: the machine view is narrower, and none of its keys is prose
    assert len(shape["machine_keys"]) < len(shape["public_keys"])
    assert not set(shape["machine_keys"]) & {
        "title",
        "what_happened",
        "impact",
        "repairability",
        "raw_detail_ref",
        "confirmed_evidence",
    }
    assert set(shape["machine_keys"]) == {
        "confidence",
        "error_code",
        "evidence",
        "next_actions",
        "provenance",
    }


def test_the_modules_use_only_shared_stdlib_on_the_both_target_version_path():
    """Static guard for the Python 3.10 *and* 3.12 target.

    Only 3.10 is installed here, so the runtime half of that claim is NOT_CHECKED; what
    *is* checkable is that no module reaches for a construct or a dependency that would
    make the pair diverge.
    """
    import inspect

    modules = (codes_mod, collector_mod, explain_mod, redaction_mod)
    allowed_roots = {
        "__future__", "collections", "dataclasses", "datetime", "hashlib", "json",
        "pathlib", "re", "types", "typing", "li",
    }
    for module in modules:
        text = inspect.getsource(module)
        assert "from __future__ import annotations" in text, module.__name__
        assert "StrEnum" not in text, module.__name__
        assert "except*" not in text, module.__name__
        assert not re.search(r"^\s*type\s+[A-Za-z_][A-Za-z0-9_]*\s*=", text, re.MULTILINE)
        assert not re.search(r"^\s+case\s+.*:\s*$", text, re.MULTILINE)
        assert not re.search(r"^\s+match\s+.*:\s*$", text, re.MULTILINE)
        for imported in re.findall(r"^(?:from|import)\s+([A-Za-z0-9_.]+)", text, re.MULTILINE):
            assert imported.split(".")[0] in allowed_roots, (module.__name__, imported)
