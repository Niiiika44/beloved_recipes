import hashlib
import re
import secrets
from datetime import datetime, timedelta

from app.modules.identity.domain.enums import InviteStatus

INVITE_TTL = timedelta(days=7)
INVITE_RETENTION = timedelta(days=30)
ACTIVE_INVITES_PER_WORKSPACE = 10
INVITE_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


def new_invite_token() -> str:
    return secrets.token_urlsafe(32)


def invite_token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def invite_status(
    *,
    used_at: datetime | None,
    revoked_at: datetime | None,
    expires_at: datetime,
    now: datetime,
) -> InviteStatus:
    if revoked_at is not None:
        return InviteStatus.REVOKED
    if used_at is not None:
        return InviteStatus.USED
    if now >= expires_at:
        return InviteStatus.EXPIRED
    return InviteStatus.ACTIVE


def is_well_formed_invite_token(token: str) -> bool:
    return INVITE_TOKEN_PATTERN.fullmatch(token) is not None
