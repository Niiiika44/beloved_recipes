import json
import uuid
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel

from app.api.pagination import CURSOR_MAX_LENGTH, decode_cursor, encode_cursor
from app.core.exceptions import InvalidCursorError
from app.modules.catalog.routes.schemas.recipes import ActiveTimeCursor, NewestCursor, TitleCursor

ID = uuid.UUID("0193f2ab-0000-7000-8000-000000000001")
MOMENT = "2026-12-24T12:00:00.123456Z"


def _raw(content: Any) -> str:
    data = content if isinstance(content, bytes) else json.dumps(content).encode()
    return urlsafe_b64encode(data).rstrip(b"=").decode()


@pytest.mark.parametrize(
    "cursor",
    [
        NewestCursor(k=datetime(2026, 12, 24, 12, 0, 0, 123456, tzinfo=UTC), id=ID),
        TitleCursor(k="Борщ «по-домашнему»", id=ID),
        TitleCursor(k="", id=ID),
        ActiveTimeCursor(k=30, id=ID),
        ActiveTimeCursor(k=None, id=ID),
    ],
)
def test_cursor_is_read_back_as_it_was_written(cursor: BaseModel) -> None:
    raw = encode_cursor(cursor)

    assert decode_cursor(raw, type(cursor)) == cursor
    assert "=" not in raw


def test_cursor_with_the_longest_title_fits_the_limit() -> None:
    raw = encode_cursor(TitleCursor(k="🍲" * 200, id=ID))

    assert len(raw) <= CURSOR_MAX_LENGTH
    assert "\\u" not in urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()


@pytest.mark.parametrize("raw", ["", "a", "%%%", "борщ", _raw(b"\xff\xfe"), _raw([]), _raw("x")])
def test_garbage_is_not_a_cursor(raw: str) -> None:
    with pytest.raises(InvalidCursorError):
        decode_cursor(raw, NewestCursor)


@pytest.mark.parametrize(
    ("model", "content"),
    [
        (NewestCursor, {"s": "newest", "k": "0001-01-01T00:00:00+14:00", "id": str(ID)}),
        (NewestCursor, {"s": "newest", "k": "9999-12-31T23:59:59-14:00", "id": str(ID)}),
        (NewestCursor, {"s": "newest", "k": "2026-12-24T12:00:00", "id": str(ID)}),
        (NewestCursor, {"s": "newest", "k": None, "id": str(ID)}),
        (NewestCursor, {"s": "newest", "k": MOMENT, "id": "abc"}),
        (NewestCursor, {"s": "newest", "k": MOMENT}),
        (NewestCursor, {"s": "newest", "k": MOMENT, "id": str(ID), "w": 1}),
        (NewestCursor, {"s": "active_time", "k": 30, "id": str(ID)}),
        (NewestCursor, {"s": "title", "k": MOMENT, "id": str(ID)}),
        (TitleCursor, {"s": "newest", "k": MOMENT, "id": str(ID)}),
        (ActiveTimeCursor, {"s": "newest", "k": 30, "id": str(ID)}),
        (TitleCursor, {"s": "title", "k": "бо\x00рщ", "id": str(ID)}),
        (TitleCursor, {"s": "title", "k": "\ud800", "id": str(ID)}),
        (TitleCursor, {"s": "title", "k": "б" * 201, "id": str(ID)}),
        (TitleCursor, {"s": "title", "k": 5, "id": str(ID)}),
        (ActiveTimeCursor, {"s": "active_time", "k": 2**31, "id": str(ID)}),
        (ActiveTimeCursor, {"s": "active_time", "k": 0, "id": str(ID)}),
        (ActiveTimeCursor, {"s": "active_time", "k": "30", "id": str(ID)}),
        (ActiveTimeCursor, {"s": "active_time", "k": True, "id": str(ID)}),
        (ActiveTimeCursor, {"s": "active_time", "id": str(ID)}),
    ],
)
def test_forged_cursor_is_refused(model: type[BaseModel], content: dict[str, Any]) -> None:
    with pytest.raises(InvalidCursorError):
        decode_cursor(_raw(content), model)
