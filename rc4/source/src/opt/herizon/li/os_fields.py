"""Literal, bounded field-name extraction for explicit form-preview requests."""
from __future__ import annotations
import re

_MARKER = re.compile(r"\b(?:fields?|columns?)\b", re.IGNORECASE)
_ACTION = re.compile(r"\b(?:extract|fill(?:\s+(?:in|out))?|populate|preview|provide|identify|return|enter|show|supply)\b", re.IGNORECASE)
_VALUE_LIST = re.compile(r"\bvalues?\s+for\s+", re.IGNORECASE)
_QUOTE_PAIRS = {"'": "'", '"': '"', "`": "`", "“": "”", "‘": "’"}
_SOURCE_CLAUSE = re.compile(
    r"\s+(?:from|using|in|within|based\s+on|according\s+to|as\s+named\s+in|as\s+listed\s+in|as\s+shown\s+in)\s+"
    r"(?:(?:the|this|that|my|our|your|an?|attached|supplied|provided|source|current|local|approved|selected|existing|staffing)\s+)*"
    r"(?:attached\s+|supplied\s+|provided\s+)?"
    r"(?:equipment\s+sheet|work\s*sheet|worksheet|record|row|form|text|document|file|profile|receipt|invoice|statement|directory|inventory|schedule|source|notes?|memo|register|sheet|table|entry|response|material|report|database|policy|guide|manual|recording|reference)\b",
    re.IGNORECASE,
)


def _quote_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    opener = None
    start = -1
    escape = False
    for index, char in enumerate(text):
        if escape:
            escape = False
            continue
        if char == "\\" and opener is not None:
            escape = True
            continue
        apostrophe_in_word = (char == "'" and index > 0 and index + 1 < len(text)
                              and text[index - 1].isalnum() and text[index + 1].isalnum())
        if apostrophe_in_word:
            continue
        if opener is None and char in _QUOTE_PAIRS:
            opener, start = _QUOTE_PAIRS[char], index
        elif opener is not None and char == opener:
            spans.append((start, index + 1))
            opener, start = None, -1
    if opener is not None:
        spans.append((start, len(text)))
    return spans


def _inside(spans: list[tuple[int, int]], index: int) -> bool:
    return any(start <= index < end for start, end in spans)


def _action_is_request(text: str, match: re.Match) -> bool:
    before = text[:match.start()].strip()
    after = text[match.end():]
    # Do not treat nominal mentions such as "the preview is missing" as commands.
    if re.match(r"\s+(?:is|was|remains|has\s+been|had\s+been)\s+(?:missing|blank|empty|unavailable|stale|broken)", after, re.IGNORECASE):
        return False
    # Reject documentation/reason-seeking questions before operation words.
    if re.match(r"^(?:what|which|where|why|how)\b", before, re.IGNORECASE):
        return False
    source_prelude = re.fullmatch(r"(?:from|using|in)\b.{0,120},", before, re.IGNORECASE) is not None
    if not source_prelude and re.search(r"\b(?:passage|glossary|handbook|manual|documentation|document|guide|notes?|checklist|paragraph|policy)\b", before, re.IGNORECASE):
        return False
    return True


def _source_end(tail: str) -> str | None:
    quote_spans = _quote_spans(tail)
    for match in _SOURCE_CLAUSE.finditer(tail):
        if _inside(quote_spans, match.start()):
            continue
        remainder = tail[match.end():]
        # A source cue inside a comma/conjunction list is ambiguous: trimming
        # here would silently return only a prefix of the user's requested list.
        if re.search(r"(?:[,;]|\band\b)\s*\S", remainder, re.IGNORECASE):
            return None
        tail = tail[:match.start()]
        break
    return tail.strip(" \t\r\n,;")


def _list_region(text: str) -> str | None:
    quote_spans = _quote_spans(text)
    markers = [m for m in _MARKER.finditer(text) if not _inside(quote_spans, m.start())]
    actions = [m for m in _ACTION.finditer(text) if not _inside(quote_spans, m.start()) and _action_is_request(text, m)]

    # Prefer an explicit field/column cue when it follows an extraction action.
    for marker in markers:
        prior_actions = [action for action in actions if action.start() < marker.start()]
        if marker.group().casefold().startswith(("field", "column")):
            # A postfix noun makes a quoted singular label explicit:
            # "preview the `Review status` field ...".
            if prior_actions and marker.group().casefold() == "field":
                prefix_end = text[:marker.start()].rstrip()
                closing = len(prefix_end)
                span = next((span for span in reversed(quote_spans) if span[1] == closing), None)
                if span is not None:
                    label = prefix_end[span[0] + 1:span[1] - 1].strip()
                    if label:
                        return label
            before = text[max(0, marker.start() - 120):marker.start()]
            explicit_header = marker.start() == 0
            # Standalone "Fields:" is itself an unambiguous user list declaration.
            if marker.group().casefold() == "fields" and re.match(r"\s*:", text[marker.end():]):
                explicit_header = True
            if not prior_actions and not explicit_header:
                continue
            tail = text[marker.end():]
            # A colon after a short source/prelude is the list delimiter in forms like
            # "enter the following fields using this row: Name and Date".
            colon = tail.find(":")
            if colon >= 0 and colon <= 100:
                tail = tail[colon + 1:]
                tail = re.sub(r"^\s*(?:(?:only|exactly|requested|named|listed|explicit|following)\s+)+", "", tail, flags=re.IGNORECASE)
            else:
                tail = re.sub(r"^\s*(?:(?:named|called|are|for|only|exactly|requested|listed|explicit|these|the|following)\s+)+", "", tail, flags=re.IGNORECASE)
            return _source_end(tail)

    # "values for X and Y" is a clear literal-value request, unlike a source question.
    for cue in _VALUE_LIST.finditer(text):
        if _inside(quote_spans, cue.start()):
            continue
        before = text[:cue.start()]
        if re.search(r"\b(?:passage|glossary|handbook|manual|documentation|document|guide|notes?|checklist|paragraph|policy)\b", before, re.IGNORECASE):
            continue
        if re.match(r"^(?:what|which|where|why|how)\b", before.strip(), re.IGNORECASE):
            continue
        return _source_end(text[cue.end():])

    # Without a noun cue, accept a direct operation only when it is phrased as a
    # request. This supports e.g. "Use the row to preview Name and Date" while
    # ignoring descriptive mentions of previews in diagnostic/document questions.
    for action in actions:
        prefix = text[:action.start()].strip()
        action_name = action.group().casefold()
        if action_name in {"identify", "show"}:
            tail_for_context = text[action.end():]
            quoted_label = any(start >= action.end() and end <= len(text)
                               and text[start + 1:end - 1].strip() for start, end in quote_spans)
            noun_context = any(marker.start() > action.start() for marker in markers)
            source_context = _SOURCE_CLAUSE.search(tail_for_context) is not None or re.search(
                r"\b(?:preview|form|record|row|document|sheet|worksheet|profile|inventory|source)\b",
                text, re.IGNORECASE)
            if not (noun_context or quoted_label or source_context):
                continue
        request_prefix = re.match(
            r"^(?:(?:please|could\s+you(?:\s+kindly)?|can\s+you(?:\s+kindly)?|would\s+you(?:\s+kindly)?|from\b.{0,90},|use\b.{0,100}\bto|for\s+this\s+preview,|read\b.{0,80}\band)\s*)+$",
            prefix, re.IGNORECASE,
        )
        conversational_prefix = re.fullmatch(r"i(?:'d| would)\s+like\s+you\s+to", prefix, re.IGNORECASE)
        no_invention_prefix = re.fullmatch(
            r"i\s+(?:do\s+not|don['’]t)\s+want\s+invented\s+values;\s*please", prefix, re.IGNORECASE)
        if prefix and not (request_prefix or conversational_prefix or no_invention_prefix):
            continue
        tail = text[action.end():]
        tail = re.sub(r"^\s+(?:(?:the|these|those|following|requested|named|explicit|listed|only|exactly|values?|fields?|columns?|for|of|are|is|:|source[- ]backed|supplied|provided)\s+)+", "", tail, flags=re.IGNORECASE)
        tail = re.sub(r"^\s*(?:a\s+)?source[- ]backed\s+preview\s+of\s+", "", tail, flags=re.IGNORECASE)
        return _source_end(tail)
    return None


def _split_list(value: str) -> list[str] | None:
    pieces, start, quote, escape = [], 0, None, False
    index = 0
    while index < len(value):
        char = value[index]
        if escape:
            escape = False
            index += 1
            continue
        if char == "\\" and quote is not None:
            escape = True
            index += 1
            continue
        apostrophe_in_word = (char == "'" and index > 0 and index + 1 < len(value)
                              and value[index - 1].isalnum() and value[index + 1].isalnum())
        if apostrophe_in_word:
            index += 1
            continue
        if quote is None and char in _QUOTE_PAIRS:
            quote = _QUOTE_PAIRS[char]
            index += 1
            continue
        if quote is not None and char == quote:
            quote = None
            index += 1
            continue
        split_at = None
        if quote is None and char in ",;":
            # Keep an Oxford comma attached to the preceding item; the following
            # conjunction is the actual separator and avoids an empty item.
            if not (char == "," and re.match(r"\s+and\b", value[index + 1:], re.IGNORECASE)):
                split_at = index
        elif quote is None and value[index:index + 3].casefold() == "and" and \
                (index == 0 or value[index - 1].isspace()) and \
                (index + 3 == len(value) or value[index + 3].isspace()):
            split_at = index
        if split_at is not None:
            pieces.append(value[start:split_at])
            start = index + (3 if value[index:index + 3].casefold() == "and" else 1)
            index = start
            continue
        index += 1
    if quote is not None:
        return None
    pieces.append(value[start:])
    result = []
    for piece in pieces:
        item = piece.strip().strip(" \t\r\n,;.:!?\u2014")
        if not item:
            return None
        if len(item) >= 2 and item[0] in _QUOTE_PAIRS and item[-1] == _QUOTE_PAIRS[item[0]]:
            item = item[1:-1].strip()
        if not item:
            return None
        result.append(item)
    return result


def extract_fields(text: str) -> list[str]:
    """Return up to eight literal user-named field labels; otherwise return [].

    The function never infers a field name from a document topic. Every returned
    string must occur literally in the original request (case preserved), and
    malformed, ambiguous, or out-of-bound lists fail closed to an empty list.
    """
    if not isinstance(text, str) or not text.strip() or len(text) > 4096:
        return []
    region = _list_region(text)
    if region is None:
        return []
    region = region.strip()
    names = _split_list(region)
    if not names or len(names) > 8:
        return []
    for name in names:
        if len(name) > 40 or not name[0].isalpha() or any(ord(char) < 32 for char in name):
            return []
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9 _-]{0,39}", name):
            return []
        if name not in text:
            return []
    if len({name.casefold() for name in names}) != len(names):
        return []
    return names
