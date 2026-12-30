"""Speech-text funnel for the Worlds voice session.

Faithful Python port of the text-preparation rules that the Local
Intelligence desktop client applies before anything reaches a TTS engine
(``local_ai_farm/desktop/src/main/voice-speak.ts``): strip code and markup,
clamp to a short spoken length, collapse repeated sentences, soften
paths/identifiers, remove spoken role prefixes, and refuse to speak text that
echoes system-prompt markers (the program-prompt-leak guard).

This module only transforms TEXT.  It never touches audio, engines or state,
and it never changes how playback success is reported (that is the voice
session's job and stays separate).
"""
from __future__ import annotations

import re
from typing import Dict

MAX_SPEAK_CHARS = 2000

_ROLE_PREFIX = re.compile(
    r"^(?:herizon\s+)?(?:manager|lead|alpha review|beta review|gamma review|"
    r"alpha|beta|gamma|reviewer|scout|research|ops|finance|comms|specialist)"
    r"(?:\s*[,:\u2014.\u2013-]+\s*|\s+)",
    re.IGNORECASE,
)

_ECHO_MARKERS = (
    "never say you lack",
    ".manifest.paths",
    "this chat does not leave",
    "you are wittlet",
    "never quote",
)

_PROMPT_ECHO_REPLACEMENT = "I am Wittlet."

_FALLBACK_LINE = "I'll keep the full answer in the chat for you to read."

# Big-O / memoized signatures that carry no spoken value.
_CODE_LINE_RE = re.compile(
    r"^(?:def|class|import|from |return |elif |else:|if __|print\(|# |// |"
    r"const |let |var |function |async |await )\b"
)
_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?(?:```|$)")
_INLINE_CODE_RE = re.compile(r"`[^`]*`")
_BIG_O_RE = re.compile(r"\bO\([^)]+\)", re.IGNORECASE)
_INDENTED_STMT_RE = re.compile(r"^\s*(?:if|for|while|try|except|with)[\s(].*:$")

_MARKUP_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_MARKUP_IT = re.compile(r"\*([^*]+)\*")
_MARKUP_UND = re.compile(r"__([^_]+)__")
_MARKUP_ONE_UND = re.compile(r"_([^_]+)_")
_MARKUP_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MARKUP_HEADING = re.compile(r"^#{1,6}\s+", re.MULTILINE)
_MARKUP_BULLET = re.compile(r"^\s*[-*+]\s+", re.MULTILINE)
_MARKUP_NUM = re.compile(r"^\s*\d+\.\s+", re.MULTILINE)
_MARKUP_LEFTOVER = re.compile(r"[*#_~`]+")

_WINDOWS_PATH = re.compile(r"[A-Za-z]:\\[^\s]+")
_MNT_PATH = re.compile(r"/mnt/[a-z]/[^\s]+")
_LONG_TOKEN = re.compile(r"\b[A-Za-z0-9_./\\-]{18,}\b")

_SPLIT_SENTENCES = re.compile(r"(?<=[.!?])\s+")
_WS = re.compile(r"\s+")


def _basename(value: str) -> str:
    name = value.split("/")[-1].split("\\")[-1] or value
    name = name.replace("_", " ").replace("-", " ").replace("+", " ")
    return re.sub(r"([a-z])([A-Z])", r"\1 \2", name)


def soften_unspeakable(text: str) -> str:
    """Replace file paths and long identifiers with spoken-friendly forms."""
    def long_token(match: re.Match) -> str:
        token = match.group(0)
        token = re.sub(r"[_.\\/+-]+", " ", token)
        return re.sub(r"([a-z])([A-Z])", r"\1 \2", token)

    text = _WINDOWS_PATH.sub(lambda m: _basename(m.group(0)), text)
    text = _MNT_PATH.sub(lambda m: _basename(m.group(0)), text)
    text = _LONG_TOKEN.sub(long_token, text)
    return text


def looks_like_code_line(line: str) -> bool:
    text = line.strip()
    if not text:
        return False
    if text.startswith("```"):
        return True
    if _CODE_LINE_RE.search(text) or _INDENTED_STMT_RE.search(text):
        return True
    if len(re.findall(r"[()[\]{}]", text)) >= 4:
        return True
    if re.search(r"memo\[|=>|::=", text):
        return True
    return False


def strip_code_for_speech(text: str) -> str:
    without_fences = _CODE_BLOCK_RE.sub("\n", text)
    kept = [
        line for line in without_fences.splitlines()
        if not looks_like_code_line(line)
    ]
    joined = " ".join(kept)
    joined = _INLINE_CODE_RE.sub(" ", joined)
    joined = _BIG_O_RE.sub(" ", joined)
    return _WS.sub(" ", joined).strip()


def strip_markup_for_speech(text: str) -> str:
    step = soften_unspeakable(strip_code_for_speech(text))
    step = _MARKUP_BOLD.sub(r"\1", step)
    step = _MARKUP_IT.sub(r"\1", step)
    step = _MARKUP_UND.sub(r"\1", step)
    step = _MARKUP_ONE_UND.sub(r"\1", step)
    step = _MARKUP_LINK.sub(r"\1", step)
    step = _MARKUP_HEADING.sub("", step)
    step = _MARKUP_BULLET.sub("", step)
    step = _MARKUP_NUM.sub("", step)
    step = _MARKUP_LEFTOVER.sub("", step)
    step = _WS.sub(" ", step)
    step = re.sub(r"\s+([.,!?])", r"\1", step)
    return step.strip()


def clamp_spoken_words(text: str, min_words: int = 1, max_words: int = 40) -> str:
    """Shorten to at most ``max_words``, preferring complete sentences."""
    words = text.split()
    if len(words) <= max_words:
        return text
    sentences = _SPLIT_SENTENCES.split(text)
    kept: list[str] = []
    count = 0
    for sentence in sentences:
        next_count = len(sentence.split())
        if kept and count + next_count > max_words:
            break
        kept.append(sentence.strip())
        count += next_count
        if count >= min_words and count <= max_words:
            break
    spoken = " ".join(kept).strip()
    if spoken and len(spoken.split()) <= max_words:
        return spoken
    return " ".join(words[:max_words])


def looks_like_prompt_echo(text: str, markers: tuple = _ECHO_MARKERS) -> bool:
    lowered = text.lower()
    return sum(1 for marker in markers if marker in lowered) >= 2


def collapse_spoken_repeats(text: str) -> str:
    """Drop repeated sentences (>=20 chars) after the first occurrence."""
    seen: set[str] = set()
    kept: list[str] = []
    for sentence in _SPLIT_SENTENCES.split(text):
        norm = _WS.sub(" ", sentence.strip().lower())
        if len(norm) >= 20 and norm in seen:
            continue
        if len(norm) >= 20:
            seen.add(norm)
        kept.append(sentence.strip())
    return " ".join(kept).strip()


def strip_spoken_role_name(text: str) -> str:
    cleaned = text.strip()
    while _ROLE_PREFIX.search(cleaned):
        cleaned = _ROLE_PREFIX.sub("", cleaned).strip()
    return cleaned


def prepare_speech_text(value: object) -> Dict[str, object]:
    """The full funnel: validate -> echo-guard -> prose -> fallbacks.

    Returns ``{"ok": True, "text": ...}`` or ``{"ok": False, "error": ...}``.
    Applied on the speech path only; chat and memory text are untouched.
    """
    if not isinstance(value, str):
        return {"ok": False, "error": "Speech text is required"}
    text = _WS.sub(" ", value.strip())
    if not text:
        return {"ok": False, "error": "Speech text is empty"}
    if looks_like_prompt_echo(text):
        return {"ok": True, "text": _PROMPT_ECHO_REPLACEMENT}
    prose = collapse_spoken_repeats(
        strip_spoken_role_name(strip_markup_for_speech(text).replace("_", " "))
    )
    from_prose = clamp_spoken_words(prose, min_words=8, max_words=40)
    if from_prose:
        if len(from_prose) > MAX_SPEAK_CHARS:
            return {
                "ok": False,
                "error": f"Speech text exceeds the {MAX_SPEAK_CHARS}-character bound",
            }
        return {"ok": True, "text": from_prose}
    leftover = [
        sentence
        for sentence in _SPLIT_SENTENCES.split(text)
        if not looks_like_code_line(sentence)
        and "```" not in sentence
        and len(sentence.split()) >= 5
    ]
    from_sentences = clamp_spoken_words(
        strip_markup_for_speech(" ".join(leftover)).replace("_", " "),
        min_words=8,
        max_words=40,
    )
    if from_sentences:
        return {"ok": True, "text": from_sentences}
    return {"ok": True, "text": _FALLBACK_LINE}