from base64 import urlsafe_b64decode, urlsafe_b64encode

from pydantic import BaseModel

from app.core.exceptions import InvalidCursorError

PAGE_LIMIT_DEFAULT = 20
PAGE_LIMIT_MAX = 100
CURSOR_MAX_LENGTH = 2048


def encode_cursor(cursor: BaseModel) -> str:
    return urlsafe_b64encode(cursor.model_dump_json().encode()).rstrip(b"=").decode()


def decode_cursor[M: BaseModel](raw: str, model: type[M]) -> M:
    try:
        return model.model_validate_json(urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except ValueError as exc:
        raise InvalidCursorError() from exc
