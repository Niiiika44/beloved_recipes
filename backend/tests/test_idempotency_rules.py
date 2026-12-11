from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any

import pytest

from app.api.exceptions import headers_for, problem_type, spec_for
from app.api.idempotency import (
    IDEMPOTENCY_RESPONSES,
    IdempotentReplayError,
    judge_repeat,
    with_idempotency,
)
from app.core.exceptions import (
    AppError,
    IdempotencyInProgressError,
    IdempotencyKeyInvalidError,
    IdempotencyKeyReusedError,
    RequestAlreadyAppliedError,
)
from app.core.idempotency import (
    IDEMPOTENCY_KEY_PATTERN,
    IDEMPOTENCY_MAX_STORED_BODY,
    IDEMPOTENCY_PURGE_BATCH,
    IDEMPOTENCY_RESPONSE_GRACE,
    IDEMPOTENCY_TTL,
    REPLAYED_HEADERS,
    StoredIdempotencyDTO,
    request_fingerprint,
)

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
PATH = "/api/v1/workspaces"
BODY = b'{"name":"Kitchen"}'
FINGERPRINT = request_fingerprint("POST", PATH, BODY)


def _stored(**overrides: Any) -> StoredIdempotencyDTO:
    values: dict[str, Any] = {
        "fingerprint": FINGERPRINT,
        "response_status": 201,
        "response_headers": {"content-type": "application/json", "location": "/w/1"},
        "response_body": b'{"id":"1"}',
        "created_at": NOW - timedelta(seconds=5),
    }
    return StoredIdempotencyDTO(**(values | overrides))


@pytest.mark.parametrize(
    "key", ["a", "x" * 255, "0190f1c2-7d4e-7a00-8000-000000000001", "!~", "K_1.2:3/4"]
)
def test_key_of_printable_ascii_up_to_255_is_accepted(key: str) -> None:
    assert IDEMPOTENCY_KEY_PATTERN.fullmatch(key) is not None


@pytest.mark.parametrize(
    "key", ["", "x" * 256, "has space", "tab\there", "кириллица", "line\nbreak", "\x7f"]
)
def test_empty_long_spaced_or_non_ascii_key_is_rejected(key: str) -> None:
    assert IDEMPOTENCY_KEY_PATTERN.fullmatch(key) is None


def test_fingerprint_is_sha256_of_method_path_and_body_bytes() -> None:
    assert sha256(b"POST\n" + PATH.encode() + b"\n" + BODY).digest() == FINGERPRINT


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PATCH", PATH, BODY),
        ("POST", "/api/v1/workspaces/other", BODY),
        ("POST", PATH, b'{"name":"Pantry"}'),
        ("POST", PATH, b'{ "name":"Kitchen"}'),
    ],
    ids=["method", "path", "body", "same-json-other-bytes"],
)
def test_fingerprint_changes_with_each_part(method: str, path: str, body: bytes) -> None:
    assert request_fingerprint(method, path, body) != FINGERPRINT


def test_lifetimes_and_limits() -> None:
    assert timedelta(hours=24) == IDEMPOTENCY_TTL
    assert timedelta(seconds=60) == IDEMPOTENCY_RESPONSE_GRACE
    assert IDEMPOTENCY_MAX_STORED_BODY == 262_144
    assert IDEMPOTENCY_PURGE_BATCH == 10_000


def test_only_safe_headers_are_replayed() -> None:
    assert REPLAYED_HEADERS == ("content-type", "location", "etag", "cache-control")


def test_other_request_under_the_same_key_is_refused() -> None:
    with pytest.raises(IdempotencyKeyReusedError):
        judge_repeat(_stored(fingerprint=b"other" * 6 + b"xx"), FINGERPRINT, NOW)


def test_key_without_response_younger_than_the_grace_is_in_progress() -> None:
    stored = _stored(
        response_status=None,
        response_headers=None,
        response_body=None,
        created_at=NOW - IDEMPOTENCY_RESPONSE_GRACE + timedelta(seconds=1),
    )

    with pytest.raises(IdempotencyInProgressError) as caught:
        judge_repeat(stored, FINGERPRINT, NOW)

    assert caught.value.retry_after_seconds == 1


def test_key_without_response_after_the_grace_is_already_applied() -> None:
    stored = _stored(
        response_status=None,
        response_headers=None,
        response_body=None,
        created_at=NOW - IDEMPOTENCY_RESPONSE_GRACE,
    )

    with pytest.raises(RequestAlreadyAppliedError):
        judge_repeat(stored, FINGERPRINT, NOW)


def test_response_without_kept_body_is_already_applied_at_once() -> None:
    stored = _stored(response_body=None, created_at=NOW - timedelta(seconds=1))

    with pytest.raises(RequestAlreadyAppliedError):
        judge_repeat(stored, FINGERPRINT, NOW)


def test_kept_response_is_replayed_as_it_was() -> None:
    with pytest.raises(IdempotentReplayError) as caught:
        judge_repeat(_stored(), FINGERPRINT, NOW)

    assert (caught.value.status, caught.value.headers, caught.value.body) == (
        201,
        {"content-type": "application/json", "location": "/w/1"},
        b'{"id":"1"}',
    )


def test_empty_kept_body_of_204_is_replayed() -> None:
    stored = _stored(response_status=204, response_headers=None, response_body=b"")

    with pytest.raises(IdempotentReplayError) as caught:
        judge_repeat(stored, FINGERPRINT, NOW)

    assert (caught.value.status, caught.value.headers, caught.value.body) == (204, {}, b"")


@pytest.mark.parametrize(
    ("error", "status", "kind"),
    [
        (IdempotencyKeyInvalidError("bad"), 422, "idempotency-key-invalid"),
        (IdempotencyKeyReusedError("reused"), 422, "idempotency-key-reused"),
        (
            IdempotencyInProgressError("busy", retry_after_seconds=1),
            409,
            "idempotency-key-in-progress",
        ),
        (RequestAlreadyAppliedError("done"), 409, "request-already-applied"),
    ],
)
def test_key_errors_have_their_status_and_type(error: AppError, status: int, kind: str) -> None:
    assert spec_for(error).status == status
    assert problem_type(error.code) == f"/problems/{kind}"


def test_in_progress_tells_when_to_retry() -> None:
    assert headers_for(IdempotencyInProgressError("busy", retry_after_seconds=1)) == {
        "Retry-After": "1"
    }


def test_key_errors_are_added_to_responses_that_lack_them() -> None:
    merged = with_idempotency({204: {"description": "Done"}})

    assert merged[204] == {"description": "Done"}
    assert "idempotency-key-in-progress" in merged[409]["description"]
    assert "request-already-applied" in merged[409]["description"]
    assert "idempotency-key-invalid" in merged[422]["description"]
    assert "idempotency-key-reused" in merged[422]["description"]
    assert merged[409]["description"] == "An" + IDEMPOTENCY_RESPONSES[409][2:]
    assert "Idempotency-Key" in merged[409]["description"]


def test_key_errors_extend_the_endpoints_own_description() -> None:
    own: dict[int | str, dict[str, Any]] = {409: {"description": "Quota is exhausted"}}

    merged = with_idempotency(own)

    assert merged[409]["description"].startswith("Quota is exhausted; or ")
    assert "idempotency-key-in-progress" in merged[409]["description"]
    assert own == {409: {"description": "Quota is exhausted"}}
