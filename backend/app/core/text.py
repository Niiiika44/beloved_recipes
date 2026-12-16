import unicodedata
from typing import Literal

LineProblem = Literal["empty", "too_long", "bad_characters"]

ALLOWED_FORMAT_CHARACTERS = frozenset({"‍"})


def has_control_characters(value: str, allowed: frozenset[str] = frozenset()) -> bool:
    return any(
        unicodedata.category(character).startswith("C") and character not in allowed
        for character in value
    )


def normalize_line(raw: str) -> str:
    return unicodedata.normalize("NFC", raw).strip()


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
