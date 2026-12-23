import unicodedata
from typing import Literal

LineProblem = Literal["empty", "too_long", "bad_characters"]

ALLOWED_FORMAT_CHARACTERS = frozenset({"‍"})
TEXT_LINE_BREAKS = ("\r\n", "\r", "\v", "\f", "\x85", "\u2028", "\u2029")
TEXT_KEPT_CHARACTERS = ALLOWED_FORMAT_CHARACTERS | {"\n"}


def has_control_characters(value: str, allowed: frozenset[str] = frozenset()) -> bool:
    return any(
        unicodedata.category(character).startswith("C") and character not in allowed
        for character in value
    )


def normalize_line(raw: str) -> str:
    return unicodedata.normalize("NFC", raw).strip()


def normalize_text(raw: str) -> str:
    text = raw
    for line_break in TEXT_LINE_BREAKS:
        text = text.replace(line_break, "\n")
    printable = "".join(
        character
        for character in text.replace("\t", " ")
        if character in TEXT_KEPT_CHARACTERS or not unicodedata.category(character).startswith("C")
    )
    return unicodedata.normalize("NFC", printable).strip()


def line_problem(line: str, max_length: int) -> LineProblem | None:
    if not line:
        return "empty"
    if len(line) > max_length:
        return "too_long"
    if has_control_characters(line, allowed=ALLOWED_FORMAT_CHARACTERS):
        return "bad_characters"
    return None


def search_key(raw: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", raw).casefold().replace("ё", "е").split())
