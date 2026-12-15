import pytest

from li.os_fields import extract_fields


@pytest.mark.parametrize(("query", "expected"), [
    ("Please extract the explicit fields: Policy number and Effective date from this record.",
     ["Policy number", "Effective date"]),
    ("Use the supplied form to preview Applicant name, Case ID, and Submission date.",
     ["Applicant name", "Case ID", "Submission date"]),
    ("From the attached row, provide `Course title`; `Completion status`.",
     ["Course title", "Completion status"]),
    ("Please enter the following fields using the supplied row: Serial code and Inspection date.",
     ["Serial code", "Inspection date"]),
    ("Fields: 'Account Number', `Start date`; Email address from source.",
     ["Account Number", "Start date", "Email address"]),
    ("Return values for fields: Contact person, Office extension, using the supplied directory.",
     ["Contact person", "Office extension"]),
    ("For this preview, identify Invoice reference and Amount due.",
     ["Invoice reference", "Amount due"]),
    ("Show a preview of the columns invoice number, due date from the statement.",
     ["invoice number", "due date"]),
    ("Return values for the fields manager name and review period based on the source.",
     ["manager name", "review period"]),
    ("Fill employee code and weekly hours in the current staffing profile.",
     ["employee code", "weekly hours"]),
    ("Provide fields: Approval class and Renewal date according to the attached memo.",
     ["Approval class", "Renewal date"]),
])
def test_extract_fields_returns_only_literal_names_and_strips_source_clauses(query, expected):
    assert extract_fields(query) == expected


@pytest.mark.parametrize("query", [
    "Find the handbook passage defining ‘email’ and ‘field’; I only need the explanation.",
    "Find the glossary entry that uses ‘populate’ as a term.",
    "The form preview is missing a value that is present in the source text. What should I inspect?",
    "The preview is missing one field after the update; help me diagnose the problem.",
    "Which document explains the meaning of ‘provide fields’?",
    "The field list in the local manual is incomplete; what should I check?",
    "What does the guide say about previewing software choices?",
])
def test_extract_fields_ignores_document_and_diagnostic_mentions(query):
    assert extract_fields(query) == []


def test_extract_fields_keeps_literal_casing_and_hyphenation():
    assert extract_fields("Extract fields: Customer ID; On-call contact from notes.") == [
        "Customer ID", "On-call contact"]


def test_extract_fields_rejects_too_many_names_without_truncating_list():
    query = "Fields: A, B, C, D, E, F, G, H, I"
    assert extract_fields(query) == []


def test_extract_fields_rejects_names_over_forty_characters():
    long_name = "A" * 41
    assert extract_fields(f"Fields: {long_name} and Status") == []


def test_extract_fields_requires_a_user_requested_literal_list():
    assert extract_fields("What is the retention period stated in the records policy?") == []
    assert extract_fields("") == []
    assert extract_fields(None) == []


def test_literal_labels_that_begin_with_in_are_not_mistaken_for_cue_words():
    assert extract_fields("Fields: In service date and Start date") == ["In service date", "Start date"]


def test_ascii_label_contract_accepts_embedded_digits_and_safe_separators():
    assert extract_fields("Fields: Build 42 and Owner_ID") == ["Build 42", "Owner_ID"]


@pytest.mark.parametrize("query", [
    "Fields: Owner's name and Department",
    "Fields: Contract/ID and Department",
])
def test_literal_label_contract_rejects_unsupported_punctuation(query):
    assert extract_fields(query) == []


def test_apostrophes_inside_contractions_do_not_open_quote_spans():
    assert extract_fields("I don't want invented values; please extract Name and Email.") == ["Name", "Email"]
    assert extract_fields("I'd like you to extract Name and Email from the supplied record.") == ["Name", "Email"]
    assert extract_fields("Please extract Name and Email from the note that isn't finalized.") == ["Name", "Email"]


def test_source_document_prelude_can_introduce_an_explicit_extraction_request():
    assert extract_fields("From the supplied document, extract Name and Email from this record.") == ["Name", "Email"]


def test_trailing_allowed_hyphen_is_preserved_as_part_of_literal_name():
    assert extract_fields("Fields: Build- and Status") == ["Build-", "Status"]


def test_source_like_words_inside_quoted_field_name_are_not_trimmed():
    assert extract_fields('Fields: "Owner in record" and Status') == ["Owner in record", "Status"]


def test_ambiguous_source_clause_inside_unquoted_list_rejects_entire_list():
    assert extract_fields("Fields: Owner in record and Status") == []
    assert extract_fields("Fields: Name, Email from record, Date") == []


@pytest.mark.parametrize(("query", "expected"), [
    ("Would you kindly preview the `Review status` field in the supplied equipment sheet?",
     ["Review status"]),
    ("Could you kindly preview the 'Asset tag' field as named in the worksheet?",
     ["Asset tag"]),
    ("Please fill the inspection date as shown in the equipment sheet.",
     ["inspection date"]),
    ("Would you kindly identify the `Owner name` field from the source form?",
     ["Owner name"]),
])
def test_polite_postfix_field_labels_and_source_sheet_phrases(query, expected):
    assert extract_fields(query) == expected


@pytest.mark.parametrize("query", [
    "Identify the installed distro in this box.",
    "Show the catalog entries.",
    "Could you identify installed apps on this computer?",
])
def test_generic_inventory_requests_are_not_treated_as_field_extraction(query):
    assert extract_fields(query) == []
@pytest.mark.parametrize('text', [
    'The `Contact ID` field remains blank.',
    'The handbook explains the `Contact ID` field.',
    'Why is the `Contact ID` field missing?',
])
def test_postfix_field_requires_an_actual_preview_request(text):
    assert extract_fields(text) == []


@pytest.mark.parametrize('text', ['Show `Badge number` and `Entry time`.',
                                'Could you identify "Badge number" and "Entry time"?'])
def test_direct_quoted_labels_do_not_require_a_field_noun(text):
    assert extract_fields(text) == ['Badge number', 'Entry time']
