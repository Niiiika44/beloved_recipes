import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import UUID

IDEMPOTENCY_KEY_PATTERN = re.compile(r"[\x21-\x7e]{1,255}")  # ASCII
IDEMPOTENCY_TTL = timedelta(hours=24)
IDEMPOTENCY_RESPONSE_GRACE = timedelta(seconds=60)
IDEMPOTENCY_MAX_STORED_BODY = 262_144
IDEMPOTENCY_PURGE_BATCH = 10_000
REPLAYED_HEADERS = ("content-type", "location", "etag", "cache-control")


def request_fingerprint(method: str, path: str, body: bytes) -> bytes:
    return sha256(method.encode() + b"\n" + path.encode() + b"\n" + body).digest()


@dataclass(frozen=True, slots=True)
class IdempotencyClaim:
    user_id: UUID
    key: str
    fingerprint: bytes


@dataclass(frozen=True, slots=True)
class StoredIdempotencyDTO:
    fingerprint: bytes
    response_status: int | None
    response_headers: dict[str, str] | None
    response_body: bytes | None
    created_at: datetime
